"""Lost answers between the client and a real server. After each, the test counts the records."""

from __future__ import annotations

import re
import socket
import threading
import unittest
from collections.abc import Callable

import lobsterdb
from support import Attack, FalseServer, RealServer, both

THINGS = {
    "op": "create_collection",
    "collection": "things",
    "fields": [{"name": "n", "type": "int"}],
}
INSERT = [{"op": "insert", "collection": "things", "record": {"n": 1}}]
BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"


def is_write(request: bytes) -> bool:
    return request.startswith(b"POST /v1/write ")


class KeysReal(Attack):
    def setUp(self) -> None:
        self.server = RealServer()
        self.addCleanup(self.server.close)
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            client.write([THINGS])

    def forward(self, request: bytes) -> bytes:
        """Gives the request to the server, and returns its complete answer."""
        with socket.create_connection(("127.0.0.1", self.server.port), 10) as connection:
            connection.sendall(request)
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(65536)
            length = re.search(rb"(?i)\r\ncontent-length: (\d+)", data)
            assert length
            size = data.index(b"\r\n\r\n") + 4 + int(length[1])
            while len(data) < size:
                data += connection.recv(65536)
        return data

    def relay(self, *losses: Callable[[bytes], bytes | None]) -> FalseServer:
        """Each loss gets one write and returns what the client gets for it."""
        left = list(losses)

        def reply(request: bytes, _: int) -> bytes | None:
            if is_write(request) and left:
                return left.pop(0)(request)
            return self.forward(request)

        return self.false(reply, has_check=False)

    def count(self) -> int:
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            return len(client.query("things").rows)

    def lost(self, request: bytes) -> None:
        self.forward(request)

    def crashed(self, request: bytes) -> None:
        self.forward(request)
        self.server.restart()

    @both
    def test_a_saved_write_with_a_lost_answer(self, kind) -> None:
        def bad_gateway(request: bytes) -> bytes:
            self.forward(request)
            return BAD_GATEWAY

        for losses in (
            [self.lost],
            [self.crashed],
            [bad_gateway],
            [self.lost, self.crashed],
        ):
            before = self.count()
            relay = self.relay(*losses)
            with kind(relay.url, self.server.token, write_keys=True) as client:
                saved = client.write(INSERT)
            self.assertTrue(saved.replayed)
            self.assertEqual(len(saved.inserted_ids), 1)
            self.assertIsNotNone(saved.inserted_ids[0])
            self.assertEqual(self.count(), before + 1)
            self.assertEqual(sum(map(is_write, relay.requests)), len(losses) + 1)

    @both
    def test_a_write_that_did_not_arrive(self, kind) -> None:
        before = self.count()
        relay = self.relay(lambda _: None)
        with kind(relay.url, self.server.token, write_keys=True) as client:
            self.assertFalse(client.write(INSERT).replayed)
        self.assertEqual(self.count(), before + 1)

    @both
    def test_without_keys(self, kind) -> None:
        before = self.count()
        relay = self.relay(self.lost)
        with kind(relay.url, self.server.token) as client:
            self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write(INSERT))
        self.assertEqual(len(relay.requests), 1)
        self.assertEqual(self.count(), before + 1)

    @both
    def test_edit_saves_one_time(self, kind) -> None:
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            [id] = client.write(INSERT).inserted_ids
        relay = self.relay(self.lost)
        with kind(relay.url, self.server.token, write_keys=True) as client:
            saved = client.edit("things", id, ["n"], lambda one: {"n": one["n"] + 1})
        self.assertTrue(saved.replayed)
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            [[n]] = client.query("things | where id = $id | select n", {"id": id}).rows
        self.assertEqual(n, 2)

    @both
    def test_two_programs_with_one_token(self, kind) -> None:
        before = self.count()
        # Every second write loses its answer, so no write loses more than one.
        lock, seen = threading.Lock(), set[bytes]()

        def reply(request: bytes, _: int) -> bytes | None:
            data = self.forward(request)
            [key] = re.findall(rb"\r\nIdempotency-Key: (\S+)", request) or [b""]
            with lock:
                is_first = key not in seen
                seen.add(key)
                is_lost = is_write(request) and is_first and len(seen) % 2 == 0
            return None if is_lost else data

        relay = self.false(reply, has_check=False)
        results: list[lobsterdb.WriteResult] = []

        def work() -> None:
            with kind(relay.url, self.server.token, write_keys=True) as client:
                results.extend(client.write(INSERT) for _ in range(10))

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        ids = {id for one in results for id in one.inserted_ids}
        self.assertEqual((len(results), len(ids)), (20, 20))
        self.assertGreater(sum(one.replayed for one in results), 5)
        self.assertEqual(self.count(), before + 20)

    @both
    def test_each_valid_token_can_ask_about_keys(self, kind) -> None:
        for role in ("admin", "write", "read"):
            token = self.server.add_token(f"{role}-{kind.__name__}", role)
            relay = self.relay()
            with kind(relay.url, token, write_keys=True) as client:
                if role == "read":
                    self.fails(lobsterdb.AuthError, lambda c=client: c.write(INSERT))
                else:
                    client.write(INSERT)
            self.assertIn(b"\r\nIdempotency-Key: ", relay.requests[1])


if __name__ == "__main__":
    unittest.main()
