"""Servers that send wrong or dangerous answers."""

from __future__ import annotations

import contextlib
import json
import pickle
import socket
import tempfile
import time
import unittest
from pathlib import Path

import lobsterdb
from support import MARKER, OK, WRITE, Attack, answer, both, result


class Answers(Attack):
    @both
    def test_sdk_04_no_redirect(self, kind) -> None:
        other = self.false(OK)
        for status in (301, 302, 303, 307, 308):
            server = self.false(answer({}, status, f"Location: {other.url}/v1/query"))
            with kind(server.url, MARKER) as client:
                error = self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
                self.assertEqual(error.code, "redirect_refused")
                self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
        self.assertEqual(other.connections, 0)

    @both
    def test_an_answer_with_two_meanings_is_an_error(self, kind) -> None:
        body = json.dumps(result([[1]], "int")).encode()
        size = f"Content-Length: {len(body)}"
        kind_of = "Content-Type: application/json"
        chunked = b"%x\r\n%b\r\n0\r\n\r\n" % (len(body), body)

        def raw(*lines: str, body: bytes = body, first: str = "HTTP/1.1 200 OK") -> bytes:
            return "\r\n".join([first, kind_of, *lines, "", ""]).encode("latin-1") + body

        wrong = {
            "two lengths": raw(size, "Content-Length: 5"),
            "the same length two times": raw(size, size),
            "a list of lengths": raw(f"{size}, {len(body)}"),
            "a negative length": raw("Content-Length: -1"),
            "a length with a sign": raw(size.replace(": ", ": +")),
            "no length": raw(),
            "length and chunks": raw(size, "Transfer-Encoding: chunked", body=chunked),
            "an unknown coding": raw("Transfer-Encoding: gzip, chunked", body=chunked),
            "a wrong chunk": raw("Transfer-Encoding: chunked", body=b"-5\r\nabc"),
            "a chunk with a wrong end": raw("Transfer-Encoding: chunked", body=b"1\r\nabc"),
            "a trailer": raw("Transfer-Encoding: chunked", body=chunked[:-2] + b"A: b\r\n\r\n"),
            "compression": raw(size, "Content-Encoding: gzip"),
            "a line that continues": raw(size, " more"),
            "a space before the colon": raw(size.replace(":", " :")),
            "a line end without CR": raw(size + "\nX: 1"),
            "HTTP/1.0": raw(size, first="HTTP/1.0 200 OK"),
            "HTTP/2": raw(size, first="HTTP/2 200"),
            "another protocol": b"SSH-2.0-OpenSSH_9.9\r\n\r\n",
            "a very long head": raw("X: " + "a" * 40000, size),
            "many early answers": b"HTTP/1.1 103 Early\r\n\r\n" * 10 + raw(size),
            "another type": raw(size).replace(b"application/json", b"text/html"),
        }
        for name, data in wrong.items():
            with self.subTest(name):
                server = self.false(data)
                with kind(server.url, MARKER, timeout=5) as client:
                    self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
                    self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertEqual(len(server.requests), 2)
        good = {
            "chunks": raw("Transfer-Encoding: chunked", body=chunked),
            "an early answer": b"HTTP/1.1 100 Continue\r\n\r\n" + raw(size),
        }
        for name, data in good.items():
            with self.subTest(name), kind(self.false(data).url, MARKER) as client:
                self.assertEqual(client.query("things").rows, [[1]])

    @both
    def test_early_answers_end_soon(self, kind) -> None:
        def endless(connection: socket.socket) -> None:
            while True:
                connection.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\n")
                time.sleep(0.05)

        switch = b"HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\nUpgrade: x\r\n\r\n"
        one = b"HTTP/1.1 100 Continue\r\n\r\n"
        # The server keeps each connection open.
        for data, extra in ((switch, None), (one * 10, None), (one, endless)):
            server = self.false(data, extra=extra)
            with kind(server.url, MARKER, timeout=30) as client:
                start = time.monotonic()
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
                self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertLess(time.monotonic() - start, 2)
            self.assertEqual((len(server.requests), server.connections), (2, 2))
        # Only one early answer, and then nothing: the time limit ends it.
        with kind(self.false(one).url, MARKER, timeout=0.3) as client:
            self.fails(lobsterdb.RequestTimeout, lambda: client.query("things"))

    @both
    def test_a_second_answer_is_not_for_the_next_request(self, kind) -> None:
        false = answer(result([["false"]], "string"))
        together = self.false(OK + false)
        # The second one comes a little later, when the connection waits in the pool.
        later = self.false(OK, extra=lambda s: (time.sleep(0.05), s.sendall(false)))
        for server in (together, later):
            with kind(server.url, MARKER) as client:
                for _ in range(3):
                    self.assertEqual(client.query("things").rows, [[1]])
                    if server is later:
                        time.sleep(0.15)
            self.assertEqual(server.connections, 3)

    @both
    def test_a_connection_stays_open_only_after_a_usual_answer(self, kind) -> None:
        body = result([["1"]], "int")
        refused = {"error": {"code": "invalid_query", "message": "x"}}
        data = json.dumps(body).encode()
        chunked = b"Transfer-Encoding: chunked\r\n\r\n%x\r\n%b\r\n0\r\n\r\n" % (len(data), data)
        usual = {
            "plain": OK,
            "all headers": answer(
                body,
                200,
                *("Connection: Keep-Alive", "Keep-Alive: timeout=5, max=100", "Server: x"),
                *("Via: 1.1 x", "Date: x", "Cache-Control: no-store"),
            ),
            "an error": answer(refused, 400),
        }
        unusual = {
            "an early answer": b"HTTP/1.1 100 Continue\r\n\r\n" + OK,
            "an unknown header": answer(body, 200, "X-Other: 1"),
            "a cookie": answer(body, 200, "Set-Cookie: a=b"),
            "a header two times": answer(body, 200, "Date: x", "Date: x"),
            "close": answer(body, 200, "Connection: close"),
            "a list in Connection": answer(body, 200, "Connection: keep-alive, x"),
            "an empty Connection": answer(body, 200, "Connection:"),
            "another Keep-Alive": answer(body, 200, "Keep-Alive: x"),
            "chunks": b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Lobster-Api-Version: 1\r\n" + chunked,
            "no version": answer(body, is_lobster=False),
            "another version": OK.replace(b"Version: 1", b"Version: 2"),
            "an error of a proxy": answer(b"no", 502, kind="text/html", is_lobster=False),
            "an error without its version": answer(refused, 400, is_lobster=False),
            "an error without a code": answer({}, 400),
            "a wrong type": answer(body, kind="text/html"),
            "wrong JSON": answer(b"{"),
            "a wrong value": answer(result([["x"]], "int")),
        }
        for answers, connections in ((usual, 1), (unusual, 3)):
            for name, sent in answers.items():
                server = self.false(sent)
                with self.subTest(name), kind(server.url, MARKER, retries=0) as client:
                    for _ in range(3):
                        with contextlib.suppress(lobsterdb.LobsterError):
                            client.query("things")
                    got = len(server.requests), server.connections
                    self.assertEqual(got, (3, connections))

    @both
    def test_each_request_can_have_its_own_connection(self, kind) -> None:
        server = self.false(OK)
        with kind(server.url, MARKER, reuse_connections=False) as client:
            for _ in range(3):
                client.query("things")
        self.assertEqual((len(server.requests), server.connections), (3, 3))

    @both
    def test_sdk_12_size_and_time_have_limits(self, kind) -> None:
        huge = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n"
        with kind(self.false(huge % (1 << 40)).url, MARKER) as client:
            self.fails(lobsterdb.ProtocolError, lambda: client.query("things"))

        def endless(connection: socket.socket) -> None:
            while True:
                connection.sendall(b"10000\r\n" + b" " * 65536 + b"\r\n")

        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        with kind(self.false(head, extra=endless).url, MARKER) as client:
            self.fails(lobsterdb.ProtocolError, lambda: client.query("things"))

        def slow(connection: socket.socket) -> None:
            while True:
                connection.sendall(b" ")
                time.sleep(0.05)

        for data in (huge % 1000, b"HTTP/1.1 200 OK\r\n"):
            server = self.false(data, extra=slow)
            with kind(server.url, MARKER, timeout=0.5) as client:
                start = time.monotonic()
                self.fails(lobsterdb.RequestTimeout, lambda c=client: c.query("things"))
                self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertLess(time.monotonic() - start, 2)
                self.assertEqual(len(server.requests), 2)

    @both
    def test_sdk_14_json_makes_only_plain_data(self, kind) -> None:
        deep = b'{"a":' + b"[" * 200000 + b"]" * 200000 + b"}"
        bodies = [
            deep,
            b"[" * 100000,
            b'{"a":' * 100000,
            b"NaN",
            b"[]",
            b"",
            b"\xff",
            b'{"columns":["a"],"types":["int"],"rows":[[1' + b"0" * 5000 + b"]]}",
            json.dumps(result([[1, 2]], "int")).encode(),
            json.dumps(result([["x"]], "decimal")).encode(),
            json.dumps(result([[True]], "decimal")).encode(),
            json.dumps({**result([[1]], "int"), "rows": {"a": 1}}).encode(),
            json.dumps({**result([[1]], "int"), "stats": None}).encode(),
            json.dumps({**result([[1]], "int"), "types": [1]}).encode(),
        ]
        for body in bodies:
            with self.subTest(body[:40]), kind(self.false(answer(body)).url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
        names = ["__class__", "__reduce__"]
        special = result([["a", "b"]], "string", "string", columns=names)
        with kind(self.false(answer(special)).url, MARKER) as client:
            record = next(client.query("things").records())
            self.assertEqual((type(record), record), (dict, {"__class__": "a", "__reduce__": "b"}))

    def test_two_columns_with_one_name_lose_no_value(self) -> None:
        body = result([[1, 2]], "int", "int", columns=["a", "a"])
        with lobsterdb.Client(self.false(answer(body)).url, MARKER) as client:
            got = client.query("things")
            self.assertEqual(got.rows, [[1, 2]])
            self.fails(lobsterdb.ProtocolError, got.records)

    @both
    def test_sdk_07_data_is_in_no_text_of_a_result(self, kind) -> None:
        body = {"error": {"message": "PRIVATE", "hint": "PRIVATE", "start": 1, "end": 2}}
        for status in (400, 401, 403, 404, 409, 413, 418, 500, 503, 507):
            server = self.false(answer(body, status))
            with kind(server.url, MARKER, retries=0) as client:
                for action in (lambda c=client: c.query("x"), lambda c=client: c.write(WRITE)):
                    error = self.fails(lobsterdb.LobsterError, action)
                    self.assertEqual(error.server_message().message, "PRIVATE")
                    again = pickle.loads(pickle.dumps(error))
                    self.assertEqual((type(again), str(again)), (type(error), str(error)))
                    shown = [str(error), repr(error), repr(vars(error)), repr(error.args)]
                    shown += [repr(error.server_message()), repr(vars(again)), repr(again)]
                    self.assertNotIn("PRIVATE", "".join(shown))
        with kind(self.false(answer(result([["PRIVATE"]], "string"))).url, MARKER) as client:
            got = client.query("things")
            self.assertEqual(got.rows, [["PRIVATE"]])
            self.assertNotIn("PRIVATE", repr(got))

    @both
    def test_sdk_15_the_name_of_a_file_is_only_a_text(self, kind) -> None:
        name = "Content-Disposition: attachment; filename*=UTF-8''..%2F..%2Fevil"
        server = self.false(answer(b"data", 200, name, kind="application/octet-stream"))
        with tempfile.TemporaryDirectory() as folder, kind(server.url, MARKER) as client:
            before = set(Path(folder).parent.iterdir())
            self.assertEqual(client.download_file("a", 1, "f").name, "../../evil")
            to = Path(folder) / "mine"
            client.download_file("a", 1, "f", to=to)
            self.assertEqual([path.name for path in Path(folder).iterdir()], ["mine"])
            self.assertNotIn("evil", {p.name for p in set(Path(folder).parent.iterdir()) - before})
            link = Path(folder) / "link"
            link.symlink_to(Path(folder) / "target")
            self.fails(lobsterdb.ConfigError, lambda: client.download_file("a", 1, "f", to=link))
            cut = self.false(
                b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nabc", extra=lambda s: s.close()
            )
            with kind(cut.url, MARKER) as other:
                to = Path(folder) / "cut"
                self.fails(
                    lobsterdb.LobsterError, lambda: other.download_file("a", 1, "f", to=to)
                )
                self.assertFalse(to.exists())


if __name__ == "__main__":
    unittest.main()
