"""``expected`` and ``edit``: two programs never replace each other's change without a word."""

from __future__ import annotations

import json
import threading
import unittest
from decimal import Decimal

import lobsterdb
from support import FalseServer, RealServer, both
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


if __name__ == "__main__":
    unittest.main()
