"""``expected`` and ``edit``: two programs never replace each other's change without a word."""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
import unittest
import warnings
from decimal import Decimal
from unittest import mock

import lobsterdb
from lobsterdb import _edit
from support import (
    MARKER,
    REQUEST_ID,
    Attack,
    FalseServer,
    RealServer,
    answer,
    both,
    result,
    silence,
)
from test_examples import forward

FIELDS = ["n", "d", "f", "s", "m", "b", "day", "at", "meet", "kind", "owner"]
SCHEMA = [
    {
        "op": "create_collection",
        "collection": "people",
        "fields": [{"name": "s", "type": "string"}],
    },
    {
        "op": "create_collection",
        "collection": "things",
        "fields": [
            {"name": "n", "type": "int"},
            {"name": "d", "type": "decimal"},
            {"name": "f", "type": "float"},
            {"name": "s", "type": "string"},
            {"name": "m", "type": "money EUR"},
            {"name": "b", "type": "bool"},
            {"name": "day", "type": "date"},
            {"name": "at", "type": "timestamp"},
            {"name": "meet", "type": "appointment"},
            {"name": "kind", "type": "choice [new, old]"},
            {"name": "owner", "type": "link people"},
            {"name": "j", "type": "json"},
            {"name": "scan", "type": "file"},
        ],
    },
]
SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})
CHANGED = answer({"error": {"code": "record_changed", "message": "changed", "position": 1}}, 409)
PRIVATE = "PRIVATE-7341"


def update(id: int, record: dict, **more: object) -> list[dict[str, object]]:
    return [{"op": "update", "collection": "things", "id": id, "record": record, **more}]


def is_read(request: bytes) -> bool:
    return request.startswith(b"POST /v1/query ")


class Server(unittest.TestCase):
    """``expected`` and ``edit`` with a real server."""

    def setUp(self) -> None:
        self.server = RealServer()
        self.addCleanup(self.server.close)
        with self.client() as client:
            client.write(SCHEMA)

    def client(self, kind=lobsterdb.Client, **options):
        return kind(self.server.url, self.server.token, **options)

    def add(self, **record: object) -> int:
        with self.client() as client:
            [id] = client.write(
                [{"op": "insert", "collection": "things", "record": record}]
            ).inserted_ids
        assert id is not None
        return id

    def value(self, id: int, name: str) -> object:
        with self.client() as client:
            return client.query(f"things | where id = $id | select {name}", {"id": id}).rows[0][0]

    def race(self, *actions) -> list[object]:
        """Starts all actions at one time. Returns their values or errors."""
        ready, found = threading.Barrier(len(actions)), [None] * len(actions)

        def run(at: int, action) -> None:
            ready.wait(10)
            try:
                found[at] = action()
            except lobsterdb.LobsterError as error:
                found[at] = error

        threads = [threading.Thread(target=run, args=one) for one in enumerate(actions)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        return found

    def test_one_of_two_writes_with_the_same_expected_wins(self) -> None:
        id = self.add(n=0)
        with self.client() as one, self.client() as two:
            for now in range(100):
                change = update(id, {"n": now + 1}, expected={"n": now})
                found = self.race(lambda c=change: one.write(c), lambda c=change: two.write(c))
                kinds = sorted(type(value).__name__ for value in found)
                self.assertEqual(kinds, ["RecordChangedError", "WriteResult"], now)
        self.assertEqual(self.value(id, "n"), 100)

    def test_without_expected_both_writes_succeed(self) -> None:
        id = self.add(n=0)
        with self.client() as one, self.client() as two:
            found = self.race(
                lambda: one.write(update(id, {"n": 1})), lambda: two.write(update(id, {"n": 2}))
            )
        self.assertEqual([type(value).__name__ for value in found], ["WriteResult"] * 2)

    @both
    def test_a_delete_and_a_dry_run_compare_too(self, kind) -> None:
        id = self.add(n=1)
        with self.client(kind) as client:
            delete = {"op": "delete", "collection": "things", "id": id, "expected": {"n": 2}}
            for call in (client.write, client.dry_run):
                with self.assertRaises(lobsterdb.RecordChangedError) as caught:
                    call([delete])
                error = caught.exception
                self.assertEqual((error.code, error.status), ("record_changed", 409))
                self.assertNotIsInstance(error, lobsterdb.RequestError)
                self.assertEqual(error.server_message().position, 1)
            client.write([delete | {"expected": {"n": 1}}])

    @both
    def test_clients_that_add_one_lose_nothing(self, kind) -> None:
        id = self.add(n=0)

        def add(client) -> None:
            for _ in range(10):
                while True:
                    try:
                        client.edit("things", id, ["n"], lambda one: {"n": one["n"] + 1})
                        break
                    except lobsterdb.RecordChangedError:
                        # Five runs were not sufficient, and nothing was saved.
                        pass

        clients = [self.client(kind) for _ in range(5)]
        found = self.race(*[lambda c=client: add(c) for client in clients])
        for client in clients:
            client.__exit__(None, None, None)
        self.assertEqual(found, [None] * 5)
        self.assertEqual(self.value(id, "n"), 50)

    def test_changes_to_different_fields_both_stay(self) -> None:
        id = self.add(n=1, s="a")
        with self.client() as one, self.client() as two:
            for now in range(20):
                found = self.race(
                    lambda n=now: one.edit("things", id, ["n"], lambda _: {"n": n}),
                    lambda n=now: two.edit("things", id, ["s"], lambda _: {"s": str(n)}),
                )
                self.assertEqual([type(value).__name__ for value in found], ["WriteResult"] * 2)
                self.assertEqual((self.value(id, "n"), self.value(id, "s")), (now, str(now)))

    @both
    def test_each_type_comes_back_as_it_was_read(self, kind) -> None:
        with self.client() as client:
            person = {"op": "insert", "collection": "people", "record": {"s": "Ada"}}
            [owner] = client.write([person]).inserted_ids
        full = {
            "n": 2**63 - 1,
            "d": "12345678901234567890.123456789",
            "f": 0.1 + 0.2,
            "s": '"é😀\\ \u2028\x00',
            "m": "0.10",
            "b": False,
            "day": "2026-12-24",
            "at": "2026-01-02T03:04:05.123456Z",
            "meet": "2026-01-02T03:04:00[Europe/Berlin]",
            "kind": "old",
            "owner": owner,
        }
        others = [{"f": value} for value in (5e-324, 1e300, -0.0, 1e22, 100.0)]
        for record in [full, {}, *others]:
            id = self.add(**record)
            with self.subTest(record), self.client(kind) as client:
                seen = []

                def change(one: dict, seen=seen) -> dict[str, str]:
                    seen.append(dict(one))
                    # The client keeps the values that it read.
                    one.clear()
                    return {"s": "new"}

                saved = client.edit("things", id, FIELDS, change, reason=f"why {id}")
                self.assertEqual(len(seen), 1)
                self.assertEqual(list(seen[0]), FIELDS)
                newest = client.history(limit=1).entries[0]
                self.assertEqual(newest["change"], saved.change)
                self.assertEqual((newest["reason"], self.value(id, "s")), (f"why {id}", "new"))

    # The server of 53f76d8 writes this number with 309 digits, and does not read them again.
    @unittest.expectedFailure
    def test_the_largest_float_comes_back(self) -> None:
        id = self.add(f=1.7976931348623157e308)
        with self.client() as client:
            client.edit("things", id, ["f"], lambda _: {"f": 1.0})

    @both
    def test_the_function_can_return_its_argument(self, kind) -> None:
        id = self.add(n=1, d="1.50", s="a")

        def change(one: dict) -> dict:
            one["d"] *= 2
            return one

        with self.client(kind) as client:
            client.edit("things", id, ["n", "d", "s"], change)
        self.assertEqual(self.value(id, "d"), Decimal(3))
        self.assertEqual((self.value(id, "n"), self.value(id, "s")), (1, "a"))

    @both
    def test_a_missing_and_a_hidden_record(self, kind) -> None:
        with self.client(kind) as client:
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.edit("things", 99, ["n"], self.fail)
            error = caught.exception
            self.assertEqual((error.code, error.operation), ("record_not_found", "edit"))
            # The connection stays good.
            self.assertEqual(len(getattr(client, "inner", client)._idle), 1)

    @both
    def test_a_file_a_json_and_a_computed_field(self, kind) -> None:
        id = self.add(n=1, j={"a": 1})
        with self.client(kind) as client:
            for name in ("j", "scan"):
                with self.assertRaises(lobsterdb.ConfigError):
                    client.edit("things", id, ["n", name], self.fail)
            twice = [{"name": "twice", "expression": "n * 2"}]
            client.write([{"op": "set_computed", "collection": "things", "computed": twice}])
            runs = []
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.edit("things", id, ["twice"], lambda _: runs.append(1) or {"twice": 1})
            self.assertEqual((caught.exception.code, len(runs)), ("invalid_value", 1))
        self.assertEqual(self.value(id, "n"), 1)

    @both
    def test_a_counter_with_cut_connections(self, kind) -> None:
        id = self.add(n=0)
        counts = {"certain": 0, "unknown": 0}

        def reply(request: bytes, count: int) -> bytes | None:
            if is_read(request):
                return forward(self.server.port, request)
            # Of three writes, one is saved without an answer, and one does not arrive.
            sent = None if count % 3 == 1 else forward(self.server.port, request)
            return None if count % 3 == 0 else sent

        between = FalseServer(reply)
        self.addCleanup(between.close)
        with kind(between.url, self.server.token) as client:
            for _ in range(30):
                try:
                    client.edit("things", id, ["n"], lambda one: {"n": one["n"] + 1})
                    counts["certain"] += 1
                except lobsterdb.UnknownOutcomeError:
                    counts["unknown"] += 1
        self.assertGreater(min(counts.values()), 0, counts)
        value = self.value(id, "n")
        self.assertGreaterEqual(value, counts["certain"])
        self.assertLessEqual(value, sum(counts.values()))


class Rules(Attack):
    """The rules of ``edit`` with a server that answers as the test wants."""

    def record(self, *values: object, types=("int",), columns=("n",)) -> bytes:
        return answer(result([list(values or ("1",))], *types, columns=list(columns)))

    def serve(self, *writes: bytes | None, read: bytes | None = None) -> FalseServer:
        """Gives ``writes`` one after the other, and the last one again and again."""
        left = list(writes)

        def reply(request: bytes, _count: int) -> bytes | None:
            if is_read(request):
                return read or self.record()
            return left.pop(0) if len(left) > 1 else left[0]

        return self.false(reply)

    def writes_of(self, server: FalseServer) -> list[bytes]:
        return [one.partition(b"\r\n\r\n")[2] for one in server.requests if not is_read(one)]

    @both
    def test_the_requests(self, kind) -> None:
        values = ["7", "24.50", '"é\\']
        text = json.dumps(result([values], "int", "decimal", "string", columns=["n", "d", "s"]))
        # The same values, but not as Python writes them.
        text = text.replace('"7"', '"\\u0037"').replace("[[", "[ [\n ").replace(": ", " :\t")
        types = result([["1.50"]], "float", columns=["n"])
        number = json.dumps(types).replace('"1.50"', "1.50E+0")
        cases = [
            (text, ["n", "d", "s"], r'"n":"\u0037","d":"24.50","s":"\"\u00e9\\"'),
            (number, ["n"], '"n":1.50E+0'),
        ]
        for body, fields, expected in cases:
            server = self.serve(SAVED, read=answer(body.encode()))
            with kind(server.url, MARKER) as client:
                client.edit("bills", 7, fields, lambda _: {"n": 2}, reason="why")
            [read, write] = [one.partition(b"\r\n\r\n")[2].decode() for one in server.requests]
            query = f"bills | where id = $id | select {', '.join(fields)}"
            self.assertEqual(
                json.loads(read), {"query": query, "params": {"id": 7}, "max_rows": 1}
            )
            whole = (
                f'{{"changes":[{{"expected":{{{expected}}},"op":"update","collection":"bills",'
                '"id":7,"record":{"n":2}}],"reason":"why"}'
            )
            self.assertEqual(write, whole)

    @both
    def test_wrong_arguments_send_nothing(self, kind) -> None:
        server = self.false(SAVED)
        bad = ["", "id", "ID", "a b", "a|b", "a,b", "a.b", "1a", "a#", "a\n", "$a", '"a"', "true"]
        bad += ["Desc", "a" * 101, "é" * 51, "a\u2028", "\ud800", None, 1, ["a"]]
        with kind(server.url, MARKER) as client:
            for name in bad:
                with self.subTest(repr(name)):
                    calls = [("bills", ["n", name]), (name, ["n"])]
                    for collection, fields in calls:
                        self.fails(
                            lobsterdb.ConfigError,
                            lambda c=collection, f=fields: client.edit(c, 1, f, self.fail),
                        )
            others = [
                (1, [], self.fail),
                (1, "n", self.fail),
                (1, None, self.fail),
                (1, ["n", "s", "n"], self.fail),
                (1, ["n"], None),
                (0, ["n"], self.fail),
                ("1", ["n"], self.fail),
                (True, ["n"], self.fail),
            ]
            for arguments in others:
                with self.subTest(str(arguments)):
                    self.fails(
                        lobsterdb.ConfigError, lambda a=arguments: client.edit("bills", *a)
                    )
            for time_limit in (0, -1, "1", 3601):
                self.fails(
                    lobsterdb.ConfigError,
                    lambda t=time_limit: client.edit("b", 1, ["n"], self.fail, timeout=t),
                )
        self.assertEqual(server.connections, 0)

    @both
    def test_a_name_can_have_letters_of_each_language(self, kind) -> None:
        names = ["größe", "_x", "名前", "ordre2", "true_", "नाम"]
        server = self.serve(
            SAVED, read=self.record(*["1"] * 6, types=["int"] * 6, columns=names)
        )
        with kind(server.url, MARKER) as client:
            client.edit("größe", 1, names, lambda _: {"größe": 2})
        self.assertEqual(len(self.writes_of(server)), 1)

    @both
    def test_a_wrong_type_stops_before_the_function(self, kind) -> None:
        for type_, value in [("file", None), ("json", None), ("vector", "1"), ("", "1")]:
            server = self.serve(SAVED, read=self.record(value, types=[type_]))
            with self.subTest(type_), kind(server.url, MARKER) as client:
                self.fails(
                    lobsterdb.ConfigError, lambda c=client: c.edit("b", 1, ["n"], self.fail)
                )
                self.assertEqual(len(server.requests), 1)

    @both
    def test_a_wrong_answer_to_the_read(self, kind) -> None:
        two = answer(result([["1"], ["2"]], "int", columns=["n"]))
        for read in (self.record(columns=["m"]), two, self.record("x")):
            server = self.serve(SAVED, read=read)
            with kind(server.url, MARKER) as client:
                self.fails(
                    lobsterdb.ProtocolError, lambda c=client: c.edit("b", 1, ["n"], self.fail)
                )
                self.assertEqual(self.writes_of(server), [])

    @both
    def test_a_lost_answer_to_the_read_is_no_unknown_outcome(self, kind) -> None:
        server = self.false(silence)
        with kind(server.url, MARKER, retries=1) as client:
            self.fails(
                lobsterdb.ConnectionFailed, lambda: client.edit("b", 1, ["n"], self.fail)
            )
        self.assertTrue(all(map(is_read, server.requests)))
        server = self.false(lambda *_: time.sleep(0.5))
        with kind(server.url, MARKER) as client:
            self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], self.fail, timeout=0.1),
            )

    @both
    def test_record_changed_starts_the_function_again(self, kind) -> None:
        server = self.serve(CHANGED, CHANGED, SAVED)
        runs = []
        with kind(server.url, MARKER) as client:
            saved = client.edit("b", 1, ["n"], lambda one: runs.append(one) or {"n": len(runs)})
        self.assertEqual((saved.change, len(runs)), (2, 3))
        self.assertEqual([is_read(one) for one in server.requests], [True, False] * 3)
        records = [json.loads(body)["changes"][0]["record"] for body in self.writes_of(server)]
        self.assertEqual(records, [{"n": 1}, {"n": 2}, {"n": 3}])

    @both
    def test_five_runs_and_their_waits(self, kind) -> None:
        server = self.serve(CHANGED, read=self.record(PRIVATE, types=["string"]))
        runs = []
        with (
            kind(server.url, MARKER) as client,
            mock.patch.object(_edit.random, "uniform", side_effect=lambda *_: 0) as chance,
        ):
            error = self.fails(
                lobsterdb.RecordChangedError,
                lambda: client.edit("b", 1, ["n"], lambda _: runs.append(1) or {"n": PRIVATE}),
            )
        self.assertEqual((len(runs), len(self.writes_of(server))), (5, 5))
        waits = [call.args[1] for call in chance.call_args_list]
        self.assertEqual(waits, [0.02, 0.04, 0.08, 0.16])
        self.assertEqual((error.code, error.operation), ("record_changed", "edit"))
        everything = [str(error), repr(error), repr(vars(error)), self.variables_of(error)]
        self.assertNotIn(PRIVATE, "".join(everything))

    @both
    def test_a_lost_answer_to_the_write_ends_it(self, kind) -> None:
        # The next answer would be record_changed. It would prove nothing.
        half = CHANGED[:-5]
        proxy = answer({"error": {"code": "record_changed", "message": "x"}}, 409, is_lobster=False)
        for name, lost in {"closed": None, "half": half, "proxy": proxy}.items():
            left, runs = [lost, CHANGED], []

            def reply(request: bytes, _count: int, left=left) -> bytes | None:
                return self.record() if is_read(request) else left.pop(0)

            def cut(connection, left=left) -> None:
                if len(left) == 1:
                    connection.close()

            server = self.false(reply, extra=cut)
            with self.subTest(name), kind(server.url, MARKER, retries=5) as client:
                self.fails(
                    lobsterdb.UnknownOutcomeError,
                    lambda c=client, r=runs: c.edit(
                        "b", 1, ["n"], lambda _: r.append(1) or {"n": 2}
                    ),
                )
                self.assertEqual((len(runs), len(left)), (1, 1))

    @both
    def test_an_answer_with_a_wrong_check_value_is_no_record_changed(self, kind) -> None:
        wrong = CHANGED.replace(
            b"\r\n", b"\r\nLobster-Request-Check: " + REQUEST_ID.encode() + b"\r\n", 1
        )
        runs = []
        server = self.serve(wrong)
        with kind(server.url, MARKER) as client:
            self.fails(
                lobsterdb.UnknownOutcomeError,
                lambda: client.edit("b", 1, ["n"], lambda _: runs.append(1) or {"n": 2}),
            )
        self.assertEqual((len(runs), len(self.writes_of(server))), (1, 1))

    @both
    def test_an_error_of_the_function_ends_it(self, kind) -> None:
        for error in (
            ValueError("mine"),
            KeyboardInterrupt(),
            lobsterdb.RecordChangedError(operation="write"),
            lobsterdb.BusyError(),
        ):
            server, runs = self.serve(SAVED), []

            def change(_: object, error=error, runs=runs) -> None:
                runs.append(1)
                raise error

            with self.subTest(repr(error)), kind(server.url, MARKER) as client:
                caught = None
                try:
                    client.edit("b", 1, ["n"], change)
                except BaseException as found:
                    caught = found
                self.assertIs(caught, error)
                self.assertEqual((len(runs), len(server.requests)), (1, 1))

    @both
    def test_what_the_function_returns(self, kind) -> None:
        async def later(_: object) -> dict[str, int]:
            return {"n": 2}

        wrong = {
            "another field": lambda _: {"n": 1, PRIVATE: 1},
            "the id": lambda _: {"id": 1},
            "no name": lambda _: {1: 1},
            "a list": lambda _: [("n", 1)],
            "a text": lambda _: "n",
            "true": lambda _: True,
            "zero": lambda _: 0,
            "a coroutine": later,
            "no value of JSON": lambda _: {"n": object()},
            "too much": lambda _: {"n": "x" * (4 << 20)},
        }
        server = self.serve(SAVED)
        with kind(server.url, MARKER) as client, warnings.catch_warnings():
            warnings.simplefilter("error")
            for name, change in wrong.items():
                with self.subTest(name):
                    error = self.fails(
                        lobsterdb.ConfigError, lambda c=change: client.edit("b", 1, ["n"], c)
                    )
                    self.assertEqual(error.operation, "edit")
                    self.assertNotIn(PRIVATE, str(error))
            for change in (lambda _: None, lambda _: {}, dict.clear):
                self.assertIsNone(client.edit("b", 1, ["n"], change))
        self.assertEqual(self.writes_of(server), [])

    @both
    def test_the_time_limit_is_for_all_runs(self, kind) -> None:
        def slow(_: object) -> dict[str, int]:
            time.sleep(0.15)
            return {"n": 2}

        server = self.serve(CHANGED)
        with kind(server.url, MARKER) as client:
            start = time.monotonic()
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], slow, timeout=0.4),
            )
            self.assertLess(time.monotonic() - start, 1)
            self.assertIn("nothing was saved", str(error))
            self.assertLess(len(self.writes_of(server)), 4)
        # The next wait would be longer than the time that is left.
        server = self.serve(CHANGED)
        with (
            kind(server.url, MARKER) as client,
            mock.patch.object(_edit.random, "uniform", return_value=30.0),
        ):
            error = self.fails(
                lobsterdb.RequestTimeout,
                lambda: client.edit("b", 1, ["n"], lambda _: {"n": 2}, timeout=5),
            )
            self.assertIn("nothing was saved", str(error))
        self.assertEqual(len(self.writes_of(server)), 1)

    def test_a_cancellation_works_during_and_between_the_runs(self) -> None:
        async def cancel(server: FalseServer, count: int) -> asyncio.CancelledError:
            async with lobsterdb.AsyncClient(server.url, MARKER) as client:
                task = asyncio.create_task(client.edit("b", 1, ["n"], lambda _: {"n": 2}))
                while len(server.requests) < count:
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.1)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError as error:
                    self.check_no_token(error)
                    return error
                raise AssertionError("not cancelled")

        with mock.patch.object(_edit.random, "uniform", return_value=30.0):
            server = self.serve(CHANGED)
            error = asyncio.run(cancel(server, 2))
            self.assertEqual(len(server.requests), 2)
            self.assertFalse(hasattr(error, "__notes__"))
        slow = self.false(lambda one, _: self.record() if is_read(one) else time.sleep(1))
        error = asyncio.run(cancel(slow, 2))
        self.assertEqual(error.__notes__, ["edit: unknown_outcome"])
        slow = self.false(lambda *_: time.sleep(1))
        error = asyncio.run(cancel(slow, 1))
        self.assertFalse(hasattr(error, "__notes__"))

    def test_both_clients_have_the_same_arguments(self) -> None:
        [one, two] = [
            inspect.signature(kind.edit) for kind in (lobsterdb.Client, lobsterdb.AsyncClient)
        ]
        self.assertEqual(one, two)


if __name__ == "__main__":
    unittest.main()
