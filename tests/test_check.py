"""Lobster-Request-Check: the client uses an answer only when it is the one to its request."""

from __future__ import annotations

import asyncio
import random
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import lobsterdb
from lobsterdb import ProtocolError, UnknownOutcomeError
from lobsterdb._http import CHECK_FAILED, Answer
from support import MARKER, OK, WRITE, Attack, answer, both, check_of, result, with_check

LINE = b"Lobster-Request-Check: "
OTHER = b"0123456789abcdef" * 2
ERROR = {"error": {"code": "not_unique", "message": "PRIVATE"}}
FILE = ("Content-Disposition: attachment; filename*=UTF-8''a.txt",)
BUSY = answer({"error": {"code": "busy", "message": "x"}}, 503, "Retry-After: 0")


def rows(number: int) -> bytes:
    return answer(result([[str(number)]], "int"))


def add(line: bytes) -> Callable[[bytes, bytes], bytes]:
    """Puts these bytes after the first line. ``%s`` becomes the value of the request."""

    def change(data: bytes, value: bytes) -> bytes:
        first, _, rest = data.partition(b"\r\n")
        return first + b"\r\n" + line.replace(b"%s", value) + rest

    return change


WRONG = {
    "missing": lambda data, _: data,
    "empty": add(LINE + b"\r\n"),
    "different": add(LINE + OTHER + b"\r\n"),
    "two times": add((LINE + b"%s\r\n") * 2),
    "right and wrong": add(LINE + b"%s\r\n" + LINE + OTHER + b"\r\n"),
    "wrong and right": add(LINE + OTHER + b"\r\n" + LINE + b"%s\r\n"),
    "two times in other letters": add(LINE + b"%s\r\n" + LINE.lower() + b"%s\r\n"),
    "a list": add(LINE + b"%s, %s\r\n"),
    "capital letters": lambda data, value: with_check(data, value.upper()),
    "quotes": add(LINE + b'"%s"\r\n'),
    "too short": lambda data, value: with_check(data, value[:-1]),
    "too long": add(LINE + b"%s0\r\n"),
    "another name": add(b"Lobster-Request-Checks: %s\r\n"),
    "a name with _": add(b"Lobster_Request_Check: %s\r\n"),
    "only in the early answer": lambda data, value: (
        b"HTTP/1.1 103 Early\r\n" + LINE + value + b"\r\n\r\n" + data
    ),
    "only in the body": lambda _, value: answer({"Lobster-Request-Check": value.decode()}),
}
RIGHT = {
    "small letters in the name": add(LINE.lower() + b"%s\r\n"),
    "spaces around the value": add(b"Lobster-Request-Check:\t %s \t\r\n"),
}


class Check(Attack):
    def reply(self, change: Callable[[bytes, bytes], bytes], data: bytes):
        return self.false(lambda request, _: change(data, check_of(request)), has_check=False)

    def is_empty(self, error: lobsterdb.LobsterError) -> None:
        """The error has nothing of the answer."""
        self.assertIsNone(error.status)
        self.assertIsNone(error.request_id)
        self.assertIsNone(error.server_message())
        self.assertNotIn("PRIVATE", str(error) + self.variables_of(error))

    @both
    def test_each_attempt_has_a_new_value(self, kind) -> None:
        # The same state of the weak source of random numbers must not give the same values.
        server = self.false(lambda _, count: OK if count % 3 == 0 else BUSY)
        for _ in range(2):
            random.seed(1)
            with kind(server.url, MARKER) as client:
                for _ in range(5):
                    client.query("things")
        upload = {"name": "a.txt", "content": b"a"}
        silent = self.false(lambda *_: None)
        calls = (
            lambda client: client.write(WRITE),
            lambda client: client.dry_run(WRITE),
            lambda client: client.describe(),
            lambda client: client.info(),
            lambda client: client.remember("a", "b"),
            lambda client: client.recall(),
            lambda client: client.try_pattern("a"),
            lambda client: client.schema(),
            lambda client: client.export("things"),
            lambda client: client.load(WRITE),
            lambda client: client.dry_run_load(WRITE),
            lambda client: client.forget(1, 1),
            lambda client: client.history(),
            lambda client: client.upload_file("a", 1, "b", **upload),
            lambda client: client.download_file("a", 1, "b"),
            lambda client: client.backup(),
            lambda client: client.health(),
            lambda client: client.ready(),
        )
        for call in calls:
            count = len(silent.requests)
            with kind(silent.url, MARKER, retries=0) as client:
                try:
                    call(client)
                except lobsterdb.LobsterError:
                    pass
            self.assertEqual(len(silent.requests), count + 1)
        requests = server.requests + silent.requests
        self.assertEqual(len(requests), 48)
        self.assertEqual(len({check_of(request) for request in requests}), 48)
        self.assertTrue(all(request.count(b"Request-Check") == 1 for request in requests))

    @both
    def test_the_value_is_from_the_safe_source(self, kind) -> None:
        server = self.false(OK)
        with mock.patch("secrets.token_hex", return_value=OTHER.decode()) as source:
            with kind(server.url, MARKER) as client:
                client.query("things")
        source.assert_called_once_with(16)
        self.assertEqual(check_of(server.requests[0]), OTHER)

    @both
    def test_a_read_with_a_wrong_value(self, kind) -> None:
        answers = {
            "200": OK,
            "401": answer(ERROR, 401),
            "409": answer(ERROR, 409),
            "503": answer(ERROR, 503, "Retry-After: 9"),
            "a redirect": answer(b"", 302, "Location: http://127.0.0.1:1/"),
            "a proxy": answer(b"PRIVATE", 502, kind="text/html", is_lobster=False),
            "an empty answer": b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n",
        }
        for name, change in WRONG.items():
            for title, data in answers.items():
                with self.subTest(name, answer=title):
                    server = self.reply(change, data)
                    with kind(server.url, MARKER, retries=5) as client:
                        error = self.fails(ProtocolError, lambda c=client: c.query("things"))
                    self.assertEqual(error.code, CHECK_FAILED)
                    self.assertIn("must support Lobster-Request-Check", str(error))
                    self.is_empty(error)
                    # One repeat, and on a new connection.
                    self.assertEqual((len(server.requests), server.connections), (2, 2))
        for name, change in RIGHT.items():
            with self.subTest(name):
                server = self.reply(change, OK)
                with kind(server.url, MARKER) as client:
                    self.assertEqual(client.query("things").rows, [[1]])

    @both
    def test_a_write_with_a_wrong_value_has_an_unknown_outcome(self, kind) -> None:
        saved = answer({"committed": True, "inserted_ids": []})
        for name, change in WRONG.items():
            for data in (saved, answer(ERROR, 409), answer(ERROR, 400), BUSY):
                with self.subTest(name, data=data[:12]):
                    server = self.reply(change, data)
                    with kind(server.url, MARKER, retries=5) as client:
                        error = self.fails(UnknownOutcomeError, lambda c=client: c.write(WRITE))
                    self.assertEqual(error.reason, CHECK_FAILED)
                    self.is_empty(error)
                    self.assertEqual(len(server.requests), 1)
        server = self.reply(with_check, saved)
        with kind(server.url, MARKER) as client:
            self.assertEqual(client.write(WRITE).inserted_ids, [])

    @both
    def test_a_file_with_a_wrong_value_is_not_written(self, kind) -> None:
        data = answer(b"PRIVATE", 200, *FILE, kind="text/plain")
        with tempfile.TemporaryDirectory() as folder:
            to = Path(folder) / "a.txt"
            for name, change in WRONG.items():
                if name == "only in the body":
                    continue
                with self.subTest(name):
                    server = self.reply(change, data)
                    with kind(server.url, MARKER) as client:
                        error = self.fails(
                            ProtocolError,
                            lambda c=client: c.download_file("a", 1, "b", to=to),
                        )
                    self.assertEqual(error.code, CHECK_FAILED)
                    self.assertFalse(to.exists())
            server = self.reply(with_check, data)
            with kind(server.url, MARKER) as client:
                client.download_file("a", 1, "b", to=to)
            self.assertEqual(to.read_bytes(), b"PRIVATE")

    @both
    def test_a_late_answer_is_never_taken(self, kind) -> None:
        # The server sends one answer too many, and it arrives together with the next request.
        # Each kind of late answer: from an old server, and one for the request before.
        for has_value in (False, True):
            last = [OTHER]

            def reply(request: bytes, count: int, last=last, has_value=has_value) -> bytes:
                mine = with_check(rows(count), check_of(request))
                late = with_check(rows(-1), last[0]) if has_value else rows(-1)
                last[0] = check_of(request)
                return mine if count % 3 == 1 else late + mine

            with self.subTest(has_value=has_value):
                server = self.false(reply, has_check=False)
                with kind(server.url, MARKER) as client:
                    for _ in range(30):
                        try:
                            [[number]] = client.query("things").rows
                        except ProtocolError as error:
                            self.assertEqual(error.code, CHECK_FAILED)
                        else:
                            self.assertEqual(number, len(server.requests))

    def after_a_good_read(self, kind, late: bytes, good: bytes, call):
        """The second request on the first connection gets a late answer before its own one."""

        def reply(request: bytes, count: int) -> bytes:
            mine = with_check(OK if count == 1 else good, check_of(request))
            return late + mine if count == 2 else mine

        server = self.false(reply, has_check=False)
        with kind(server.url, MARKER) as client:
            client.query("things")
            try:
                return call(client), server
            except lobsterdb.LobsterError as error:
                self.check_no_token(error)
                return error, server

    @both
    def test_a_late_answer_before_each_kind_of_call(self, kind) -> None:
        got, server = self.after_a_good_read(kind, rows(-1), rows(7), lambda c: c.query("things"))
        self.assertEqual(got.rows, [[7]])
        self.assertEqual((len(server.requests), server.connections), (3, 2))

        saved = answer({"committed": True, "inserted_ids": ["7"]})
        for late in (saved, answer(ERROR, 409), answer(ERROR, 401), BUSY):
            got, server = self.after_a_good_read(kind, late, saved, lambda c: c.write(WRITE))
            self.assertIsInstance(got, UnknownOutcomeError)
            self.assertEqual(got.reason, CHECK_FAILED)
            self.assertEqual(len(server.requests), 2)

        mine, other = (answer(b, 200, *FILE, kind="text/plain") for b in (b"mine", b"PRIVATE"))
        with tempfile.TemporaryDirectory() as folder:
            to = Path(folder) / "a.txt"
            got, server = self.after_a_good_read(
                kind, other, mine, lambda c: c.download_file("a", 1, "b", to=to)
            )
            self.assertEqual((got.size, to.read_bytes()), (4, b"mine"))
        got, _ = self.after_a_good_read(kind, other, mine, lambda c: c.download_file("a", 1, "b"))
        self.assertEqual(got.content, b"mine")

    @both
    def test_the_repeat_stays_inside_the_limits(self, kind) -> None:
        def run(order: str, call=lambda c: c.query("things"), **options):
            """w is a wrong value, b a busy server, and g a good answer."""

            def reply(request: bytes, count: int) -> bytes:
                step = order[count - 1]
                data = with_check(BUSY if step == "b" else OK, check_of(request))
                return OK if step == "w" else data

            server = self.false(reply, has_check=False)
            with kind(server.url, MARKER, **options) as client:
                try:
                    got = call(client)
                    found = getattr(got, "rows", got)
                except lobsterdb.LobsterError as error:
                    found = error.code
            return found, len(server.requests)

        self.assertEqual(run("wg"), ([[1]], 2))
        self.assertEqual(run("wg", retries=0), (CHECK_FAILED, 1))
        self.assertEqual(run("wbg"), ([[1]], 3))
        self.assertEqual(run("wbg", retries=1), ("busy", 2))
        self.assertEqual(run("bbwg"), (CHECK_FAILED, 3))
        self.assertEqual(run("wbwg", retries=5), (CHECK_FAILED, 3))
        for call in (lambda c: c.dry_run(WRITE), lambda c: c.backup(), lambda c: c.forget(1, 1)):
            self.assertEqual(run("wg", call)[1], 1)
        for call in (lambda c: c.health(), lambda c: c.ready()):
            self.assertEqual(run("wg", call), (True, 2))
            self.assertEqual(run("wwg", call, retries=5), (CHECK_FAILED, 2))
            self.assertEqual(run("wg", call, retries=0), (CHECK_FAILED, 1))
            self.assertEqual(run("wbg", call), (False, 2))
            self.assertEqual(run("bg", call), (False, 1))

    @both
    def test_a_look_at_the_server_after_a_broken_connection(self, kind) -> None:
        """In ``order``, x closes the connection, and g is a good answer."""
        for name in ("health", "ready"):
            for order, options, expected in (
                ("gxg", {}, (True, 3)),
                ("gxxg", {"retries": 5}, (False, 3)),
                ("gxg", {"retries": 0}, (False, 2)),
            ):
                with self.subTest(name, order=order, options=options):
                    server = self.false(
                        lambda _, count, order=order: OK if order[count - 1] == "g" else None
                    )
                    with kind(server.url, MARKER, **options) as client:
                        look = getattr(client, name)
                        self.assertTrue(look())
                        self.assertEqual((look(), len(server.requests)), expected)
            # A server that is not there gets one attempt, also with other repeats.
            server = self.false(OK)
            server.close()
            with kind(server.url, MARKER, retries=5) as client:
                with mock.patch("lobsterdb._call.random.uniform", return_value=0) as wait:
                    self.assertFalse(getattr(client, name)())
                wait.assert_not_called()
                with mock.patch("lobsterdb._call.random.uniform", return_value=0) as wait:
                    self.fails(lobsterdb.ConnectionFailed, lambda c=client: c.query("things"))
                self.assertEqual(wait.call_count, 5)

    @both
    def test_the_repeat_stays_inside_the_time(self, kind) -> None:
        def slow(*_: object) -> bytes:
            time.sleep(0.3)
            return OK

        server = self.false(slow, has_check=False)
        start = time.monotonic()
        with kind(server.url, MARKER, timeout=0.5) as client:
            self.fails(lobsterdb.LobsterError, lambda: client.query("things"))
        self.assertLess(time.monotonic() - start, 2)

    def test_the_repeat_uses_no_idle_connection(self) -> None:
        together = threading.Barrier(2)

        def reply(request: bytes, count: int) -> bytes:
            if count <= 2:
                together.wait(10)
            return OK if count == 3 else with_check(OK, check_of(request))

        server = self.false(reply, has_check=False)
        with lobsterdb.Client(server.url, MARKER) as client:
            both_ = [threading.Thread(target=client.query, args=("things",)) for _ in range(2)]
            for one in both_:
                one.start()
            for one in both_:
                one.join()
            self.assertEqual(server.connections, 2)
            client.query("things")
        self.assertEqual((len(server.requests), server.connections), (4, 3))

        async def run() -> None:
            async with lobsterdb.AsyncClient(second.url, MARKER) as client:
                await asyncio.gather(client.query("things"), client.query("things"))
                self.assertEqual(second.connections, 2)
                await client.query("things")

        second = self.false(reply, has_check=False)
        asyncio.run(run())
        self.assertEqual((len(second.requests), second.connections), (4, 3))

    def test_the_reader_keeps_nothing_of_a_wrong_answer(self) -> None:
        for change in WRONG.values():
            taken: list[bytes] = []
            reader = Answer(1000, 1000, OTHER.decode()[::-1], taken.append)
            with self.assertRaises(ProtocolError):
                reader.feed(change(OK, OTHER[::-1]))
            self.assertEqual((reader.status, reader.headers, reader.body), (0, {}, b""))
            self.assertEqual((taken, reader.is_done, reader.can_reuse), ([], False, False))


if __name__ == "__main__":
    unittest.main()
