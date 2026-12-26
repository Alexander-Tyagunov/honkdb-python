"""An export: its rows, its end, and each way in which rows can be missing."""

from __future__ import annotations

import gc
import json
import socket
import threading
import time
import tracemalloc
import unittest
import warnings
from decimal import Decimal

import lobsterdb
from lobsterdb import _export
from support import MARKER, REQUEST_ID, Attack, FalseServer, RealServer, answer, both, idle_of
from support import result as query_result

HEAD = {"columns": ["id", "total"], "types": ["int", "decimal"]}
ROWS = [["981", "1874.35"], ["17", None]]
VALUES = [[981, Decimal("1874.35")], [17, None]]


def hang_up(_: socket.socket) -> None:
    """Closes the connection after the answer."""
    raise OSError


def lines(*parts: object) -> bytes:
    return b"".join(json.dumps(part).encode() + b"\n" for part in parts)


def end(rows: int) -> dict[str, object]:
    return {"end": True, "rows": rows}


GOOD = lines(HEAD, *ROWS, end(2))


def export(body: bytes, *headers: str, kind: str = "application/x-ndjson", size: int = 0) -> bytes:
    """An answer in chunks of ``size`` bytes, or in one chunk."""
    size = size or max(len(body), 1)
    parts = [body[at : at + size] for at in range(0, len(body), size)]
    names = ["HTTP/1.1 200 OK", f"Content-Type: {kind}", "Transfer-Encoding: chunked"]
    names += ["Lobster-Api-Version: 1", f"Lobster-Request-Id: {REQUEST_ID}", *headers, "", ""]
    chunks = b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in parts)
    return "\r\n".join(names).encode() + chunks + b"0\r\n\r\n"


class Export(Attack):
    def read(self, kind, body: bytes, extra=None, **options):
        """Returns the rows that came, and the error or ``None``."""
        server = self.false(body, extra=extra)
        rows = []
        with kind(server.url, MARKER, retries=0, **options) as client:

            def run() -> None:
                with client.export("orders") as found:
                    rows.extend(found)

            try:
                run()
            except lobsterdb.LobsterError as error:
                self.check_no_token(error)
                return rows, error
        return rows, None

    @both
    def test_rows_and_their_types(self, kind) -> None:
        for size in (0, 1, 7):
            with self.subTest(size=size):
                self.assertEqual(self.read(kind, export(GOOD, size=size)), (VALUES, None))
        self.assertEqual(self.read(kind, export(lines(HEAD, end(0)))), ([], None))

    @both
    def test_the_request_and_the_names(self, kind) -> None:
        server = self.false(export(GOOD))
        with kind(server.url, MARKER) as client:
            with client.export("orders | where id = $id", {"id": 7}, zone="Europe/Berlin") as found:
                self.assertEqual(found.columns, ("id", "total"))
                self.assertEqual(found.types, ("int", "decimal"))
                rows = list(found.records())
            self.assertEqual(rows[0], {"id": 981, "total": Decimal("1874.35")})
            self.assertEqual(idle_of(client), [])
        [request] = server.requests
        self.assertTrue(request.startswith(b"POST /v1/export HTTP/1.1\r\n"))
        body = {"query": "orders | where id = $id", "params": {"id": 7}, "zone": "Europe/Berlin"}
        self.assertEqual(json.loads(request.partition(b"\r\n\r\n")[2]), body)

    @both
    def test_a_cut_at_each_byte(self, kind) -> None:
        """No cut gives a normal end or a part of a row."""
        whole = export(GOOD, size=9)
        begin = whole.index(b"\r\n\r\n") + 4
        for at in range(begin, len(whole)):
            rows, error = self.read(kind, whole[:at], hang_up)
            self.assertIsInstance(error, lobsterdb.LobsterError, at)
            self.assertEqual(rows, VALUES[: len(rows)], at)

    @both
    def test_a_connection_that_breaks_between_rows(self, kind) -> None:
        def give(connection: socket.socket) -> None:
            time.sleep(0.05)
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")

        part = export(lines(HEAD, ROWS[0]))[:-5]
        server = self.false(part, extra=lambda connection: [give(connection), connection.close()])
        with kind(server.url, MARKER) as client:
            rows = iter(client.export("orders"))
            self.assertEqual(next(rows), VALUES[0])
            error = self.fails(lobsterdb.LobsterError, lambda: next(rows))
            self.assertIsInstance(error, lobsterdb.ConnectionFailed | lobsterdb.ProtocolError)
            # The loop is over, but it never had a normal end. Nothing was sent again.
            self.assertEqual(len(server.requests), 1)

    @both
    def test_wrong_lines(self, kind) -> None:
        wrong = {
            "no end": lines(HEAD, *ROWS),
            "fewer rows": lines(HEAD, *ROWS, end(3)),
            "more rows": lines(HEAD, *ROWS, end(1)),
            "a row after the end": lines(HEAD, *ROWS, end(2), ROWS[0]),
            "two ends": lines(HEAD, *ROWS, end(2), end(2)),
            "a rest after the end": GOOD + b" ",
            "an empty line": lines(HEAD) + b"\n" + lines(end(0)),
            "no line feed": GOOD[:-1],
            "an end that is false": lines(HEAD, {"end": False, "rows": 0}),
            "an end without its number": lines(HEAD, {"end": True}),
            "a number that is a bool": lines(HEAD, ROWS[0], {"end": True, "rows": True}),
            "a number with a point": lines(HEAD) + b'{"end":true,"rows":0.0}\n',
            "an end two times": lines(HEAD) + b'{"end":true,"rows":1,"rows":0}\n',
            "a second head": lines(HEAD, HEAD, end(0)),
            "a short row": lines(HEAD, ["1"], end(1)),
            "a long row": lines(HEAD, ["1", "2", "3"], end(1)),
            "two rows in one line": lines(HEAD) + b'["1","2"],["1","2"]\n' + lines(end(2)),
            "a text": lines(HEAD, "row", end(1)),
            "a space": lines(HEAD) + b' ["1","2"]\n' + lines(end(1)),
            "a value of another type": lines(HEAD, ["x", "1"], end(1)),
            "no JSON": lines(HEAD) + b'["1",\n' + lines(end(1)),
            "a sign for the order of bytes": b"\xef\xbb\xbf" + GOOD,
            "a head without types": lines({"columns": ["id"]}, end(0)),
            "fewer types": lines({"columns": ["id", "b"], "types": ["int"]}, end(0)),
            "no head": lines(ROWS[0], end(1)),
            "only an end": lines(end(0)),
            "nothing": b"",
        }
        for name, body in wrong.items():
            with self.subTest(name):
                rows, error = self.read(kind, export(body))
                self.assertIsInstance(error, lobsterdb.ProtocolError)
                self.assertEqual(rows, VALUES[: len(rows)])
                self.assertEqual(error.operation, "export")
        for wrong_kind in ("application/json", "text/plain"):
            _, error = self.read(kind, export(GOOD, kind=wrong_kind))
            self.assertIsInstance(error, lobsterdb.ProtocolError)

    @both
    def test_names_two_times_only_in_json(self, kind) -> None:
        head = lines({"columns": ["j", "f"], "types": ["json", "file"]})
        good = head + b'[{"a":1,"a":1.5},null]\n' + lines(end(1))
        self.assertEqual(self.read(kind, export(good)), ([[{"a": 1.5}, None]], None))
        wrong = head + b'[null,{"name":"a","name":"b"}]\n' + lines(end(1))
        self.assertEqual(self.read(kind, export(wrong))[1].code, "repeated_name")

    @both
    def test_an_error_line(self, kind) -> None:
        secret = "a private text"
        for code in ("query_timeout", "internal", "a_new_code"):
            line = {"error": {"code": code, "message": secret, "hint": "ask again"}}
            for body in (lines(HEAD, ROWS[0], line), lines(line)):
                rows, error = self.read(kind, export(body))
                self.assertIs(type(error), lobsterdb.ServerError)
                self.assertEqual((error.code, error.status), (code, None))
                self.assertEqual(error.request_id, REQUEST_ID)
                self.assertEqual(error.server_message().message, secret)
                self.assertEqual(error.server_message().hint, "ask again")
                self.assertNotIn(secret, str(error) + repr(error) + repr(vars(error)))
                self.assertEqual(rows, VALUES[: len(rows)])
        _, error = self.read(kind, export(lines(HEAD, {"error": "broken"})))
        self.assertIsInstance(error, lobsterdb.ProtocolError)

    @both
    def test_sent_again_only_before_the_first_line(self, kind) -> None:
        busy = answer({"error": {"code": "busy", "message": "m"}}, 503)
        server = self.false(lambda _, count: [None, busy, export(GOOD)][count - 1])
        with kind(server.url, MARKER) as client, client.export("orders") as found:
            self.assertEqual(list(found), VALUES)
        self.assertEqual(len(server.requests), 3)
        server = self.false(export(lines(HEAD, ROWS[0])))
        with kind(server.url, MARKER) as client, client.export("orders") as found:
            self.fails(lobsterdb.ProtocolError, lambda: list(found))
        self.assertEqual(len(server.requests), 1)

    @both
    def test_an_answer_that_refuses(self, kind) -> None:
        body = {"error": {"code": "unknown_name", "message": "m", "start": 0, "end": 6}}
        server = self.false(lambda _, count: answer(body, 400) if count == 1 else export(GOOD))
        with kind(server.url, MARKER) as client:
            error = self.fails(lobsterdb.RequestError, lambda: client.export("orders"))
            self.assertEqual(error.server_message().place_in("orders"), (0, 6))
            self.assertEqual(len(idle_of(client)), 1)
            with client.export("orders") as found:
                self.assertEqual(list(found), VALUES)
            self.assertEqual(idle_of(client), [])
        self.assertEqual(server.connections, 1)

    @both
    def test_only_one_loop(self, kind) -> None:
        server = self.false(export(GOOD))
        with kind(server.url, MARKER) as client:
            found = client.export("orders")
            self.assertEqual(len(list(found)), 2)
            for again in (lambda: list(found), lambda: list(found.records())):
                error = self.fails(lobsterdb.ConfigError, again)
                self.assertEqual(error.code, "already_read")
            closed = client.export("orders")
            closed.close()
            error = self.fails(lobsterdb.ConfigError, lambda: list(closed))
            self.assertEqual(error.code, "export_closed")
            left = client.export("orders")
            rows = iter(left)
            next(rows)
            left.close()
            # The row was there already, and still the loop has no normal end.
            error = self.fails(lobsterdb.ConfigError, lambda: list(rows))
            self.assertEqual(error.code, "export_closed")

    @both
    def test_two_columns_with_one_name(self, kind) -> None:
        head = {"columns": ["a", "a"], "types": ["int", "int"]}
        server = self.false(export(lines(head, ["1", "2"], end(1))))
        with kind(server.url, MARKER) as client, client.export("orders") as found:
            error = self.fails(lobsterdb.ProtocolError, lambda: list(found.records()))
            self.assertEqual(error.code, "duplicate_columns")
            self.assertEqual(list(found), [[1, 2]])

    def endless(self, part: bytes) -> tuple[FalseServer, threading.Event]:
        """A server that sends the part again and again. The event tells that nobody reads."""
        is_closed = threading.Event()

        def send(connection: socket.socket) -> None:
            connection.settimeout(20)
            try:
                while True:
                    connection.sendall(b"%x\r\n%s\r\n" % (len(part), part))
            except OSError:
                is_closed.set()
                raise

        return self.false(export(lines(HEAD))[:-5], extra=send), is_closed

    @both
    def test_a_program_that_stops(self, kind) -> None:
        def stop(client) -> None:
            with client.export("orders") as found:
                for _ in found:
                    break

        def fail(client) -> None:
            with client.export("orders") as found:
                for _ in found:
                    raise KeyError

        def only_break(client) -> None:
            for _ in client.export("orders"):
                break

        for leave in (stop, fail, only_break):
            server, is_closed = self.endless(lines(*ROWS) * 100)
            with self.subTest(leave.__name__), kind(server.url, MARKER) as client:
                try:
                    leave(client)
                except KeyError:
                    pass
                self.assertTrue(is_closed.wait(10))
                self.assertEqual(idle_of(client), [])

    def test_an_export_that_nobody_reads(self) -> None:
        server, is_closed = self.endless(lines(*ROWS) * 100)
        with lobsterdb.Client(server.url, MARKER) as client, warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            client.export("orders")
            gc.collect()
            self.assertTrue(is_closed.wait(10))

    @both
    def test_other_calls_during_an_export(self, kind) -> None:
        def give(request: bytes, _: int) -> bytes:
            is_export = request.startswith(b"POST /v1/export")
            return export(GOOD) if is_export else answer(query_result([["1"]], "int"))

        server = self.false(give)
        with kind(server.url, MARKER, max_connections=1) as client:
            with client.export("orders") as found:
                for _ in found:
                    self.assertEqual(client.query("things").rows, [[1]])
            self.assertEqual(len(server.requests), 3)

    @both
    def test_the_time_limit(self, kind) -> None:
        begin = export(lines(HEAD, ROWS[0]))[:-5]

        def slow(connection: socket.socket) -> None:
            for _ in range(100):
                connection.sendall(b"1\r\n[\r\n")
                time.sleep(0.05)

        server = self.false(begin, extra=slow)
        with kind(server.url, MARKER) as client:
            started = time.monotonic()
            rows = iter(client.export("orders", timeout=0.4))
            next(rows)
            self.fails(lobsterdb.RequestTimeout, lambda: next(rows))
            self.assertLess(time.monotonic() - started, 2)
        # The work of the program counts too, also when the rows are already here.
        server = self.false(export(GOOD))
        with kind(server.url, MARKER) as client:
            rows = iter(client.export("orders", timeout=0.2))
            next(rows)
            time.sleep(0.25)
            self.fails(lobsterdb.RequestTimeout, lambda: next(rows))

    def test_the_usual_time_limit(self) -> None:
        with lobsterdb.Client("http://127.0.0.1:1", MARKER, timeout=1) as client:
            call = client._new_call(1, lobsterdb._requests.export("orders", None, None), None)
            self.assertEqual(call.time_limit, 660)

    @both
    def test_a_line_that_is_too_long(self, kind) -> None:
        start = export(lines(HEAD))[:-5]
        long = b"[" + b'"' + b"a" * (_export.MAX_LINE + 10)
        for tail in (b"", b'","1"]\n'):
            body = long + tail
            sent = start + b"%x\r\n%s\r\n" % (len(body), body)
            rows, error = self.read(kind, sent)
            self.assertEqual((rows, error.code), ([], "answer_too_large"))
        # A long row that the server can send.
        text = "é" * (4 << 20)
        head = {"columns": ["t"], "types": ["string"]}
        body = lines(head) + f'["{text}"]\n'.encode() + lines(end(1))
        self.assertEqual(self.read(kind, export(body, size=100_000)), ([[text]], None))

    @both
    def test_the_limits_hold_for_each_line(self, kind) -> None:
        head = {"columns": ["j"], "types": ["json"]}
        many = [list(range(900))]
        rows, error = self.read(kind, export(lines(head, *[many] * 5, end(5))), max_values=1000)
        self.assertEqual((len(rows), error), (5, None))
        rows, error = self.read(kind, export(lines(head, [list(range(2000))], end(1))),
                                max_values=1000)
        self.assertEqual((rows, error.code), ([], "answer_too_large"))

    @both
    def test_a_large_error(self, kind) -> None:
        _, error = self.read(kind, answer(b" " * (18 << 20), 400))
        self.assertEqual(error.code, "answer_too_large")

    @both
    def test_the_memory(self, kind) -> None:
        """The rows need only a small part of their bytes."""
        count, times = 4000, 12
        part = lines(["1", "2"]) * count

        def send(connection: socket.socket) -> None:
            for _ in range(times):
                connection.sendall(b"%x\r\n%s\r\n" % (len(part), part))
            tail = lines(end(count * times))
            connection.sendall(b"%x\r\n%s\r\n0\r\n\r\n" % (len(tail), tail))

        head = export(lines(HEAD))[:-5]
        server = self.false(head, extra=send)
        with kind(server.url, MARKER) as client:
            tracemalloc.start()
            self.addCleanup(tracemalloc.stop)
            with client.export("orders") as found:
                self.assertEqual(sum(1 for _ in found), count * times)
            self.assertLess(tracemalloc.get_traced_memory()[1], 2 << 20)
            tracemalloc.stop()

    def test_nothing_private_in_repr(self) -> None:
        head = {"columns": ["salary"], "types": ["int"]}
        server = self.false(export(lines(head, end(0))))
        with (
            lobsterdb.Client(server.url, MARKER) as client,
            client.export("orders | where a = 'b'") as found,
        ):
            self.assertEqual(repr(found), "Export(1 columns)")


class RealExport(unittest.TestCase):
    @both
    def test_with_a_real_server(self, kind) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        count = 30_000
        with kind(server.url, server.token) as client:
            field = {"name": "n", "type": "int"}
            text = {"name": "t", "type": "string"}
            create = {"collection": "things", "fields": [field, text]}
            changes = [
                {"op": "insert", "collection": "things", "record": {"n": n, "t": "x" * 50}}
                for n in range(count)
            ]
            client.load(changes, create=create)
            with client.export("things | sort n | select n, t") as found:
                self.assertEqual([row[0] for row in found], list(range(count)))
            # The next export works, so the server knows that this one is over.
            with client.export("things") as found:
                next(iter(found))
            with client.export("things | agg count()") as found:
                self.assertEqual(list(found), [[count]])
            with self.assertRaises(lobsterdb.RequestError):
                client.export("nothing")


if __name__ == "__main__":
    unittest.main()
