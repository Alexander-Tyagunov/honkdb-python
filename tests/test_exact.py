"""Whole numbers and amounts, against a real server: from each answer, and back as params."""

from __future__ import annotations

import unittest
from decimal import Decimal

import lobsterdb
from support import RealServer, both

TYPES = {
    "n": "int",
    "link": "link things",
    "d": "decimal",
    "euro": "money EUR",
    "yen": "money JPY",
    "dinar": "money KWD",
}
LINKS = [1, 2**53 - 1, 2**53 + 1]
VALUES = {
    "n": [0, -1, 2**53 + 1, -(2**53) - 1, 2**63 - 1, -(2**63)],
    # A link can only have the id of a record.
    "link": LINKS,
    "d": [
        "0",
        "-0.5",
        "0.1",
        "0.000000001",
        "9007199254740992.000000001",
        "12345678901234567890123456789.123456789",
        "-12345678901234567890123456789.123456789",
    ],
    "euro": ["0.00", "0.10", "-0.01", "24.50", "9007199254740993.01"],
    "yen": ["0", "-1", "1200", "9007199254740993"],
    "dinar": ["0.000", "0.100", "-0.001", "24.500", "9007199254740993.001"],
}
ALL = [
    (name, Decimal(value) if isinstance(value, str) else value)
    for name, values in VALUES.items()
    for value in values
]


def insert(**record: object) -> dict[str, object]:
    return {"op": "insert", "collection": "things", "record": record}


class Exact(unittest.TestCase):
    def same(self, got: object, wanted: object) -> None:
        # The text also has the digits after the point: 24.5 is equal to 24.50.
        self.assertEqual((type(got), str(got)), (type(wanted), str(wanted)))

    def start(self) -> RealServer:
        server = RealServer()
        self.addCleanup(server.close)
        fields = [{"name": name, "type": kind} for name, kind in TYPES.items()]
        with lobsterdb.Client(server.url, server.token) as client:
            client.write([
                {"op": "keep_history", "days": 30},
                {"op": "create_collection", "collection": "things", "fields": fields},
                *(insert(id=id) for id in LINKS),
            ])
        return server

    @both
    def test_each_number_is_exact_in_each_answer_and_back_as_a_param(self, kind) -> None:
        server = self.start()
        with kind(server.url, server.token) as client:
            for name, value in ALL:
                with self.subTest(name=name, value=value):
                    change = insert(**{name: value})
                    tried = client.dry_run([change])
                    self.same(tried.records[0]["after"][name], value)

                    saved = client.write([change])
                    [id] = saved.inserted_ids
                    by_record = client.history(collection="things", id=id).entries[0]
                    self.same(by_record["after"][name], value)
                    by_change = client.history(change=saved.change).entries[0]
                    self.same(by_change["after"][name], value)
                    self.same(by_change["id"], id)

                    read = client.query(f"things | where id = $id | select {name}", {"id": id})
                    self.same(read.rows[0][0], value)
                    self.assertEqual(list(read.types), [TYPES[name]])

                    # The value and the type of the answer go back unchanged.
                    param = lobsterdb.Param(read.types[0], read.rows[0][0])
                    for test, v in (("= $v", param), ("in $v", [param])):
                        query = f"things | where {name} {test} | select id, {name}"
                        rows = client.query(query, {"v": v}).rows
                        self.assertIn(id, [row[0] for row in rows])
                        for row in rows:
                            self.same(row[1], value)

    @both
    def test_each_number_is_exact_as_a_default(self, kind) -> None:
        server = self.start()
        # A link has no default.
        values = [one for one in ALL if one[0] != "link"]
        fields = [
            {"name": f"f{at}", "type": TYPES[name], "default": value}
            for at, (name, value) in enumerate(values)
        ]
        with kind(server.url, server.token) as client:
            client.write([{"op": "create_collection", "collection": "ready", "fields": fields}])
            saved = client.write([{"op": "insert", "collection": "ready", "record": {}}])
            for at, (_, value) in enumerate(values):
                self.same(saved.defaults[0]["record"][f"f{at}"], value)

    @both
    def test_a_result_of_a_calculation_is_exact(self, kind) -> None:
        server = self.start()
        with kind(server.url, server.token) as client:
            client.write([insert(n=2**53, d="0.1", euro="90071992547409.93")] * 3)
            [row] = client.query("things | agg sum(n), sum(d), sum(euro), count()").rows
            wanted = [3 * 2**53, Decimal("0.3"), Decimal("270215977642229.79"), 6]
            for got, value in zip(row, wanted, strict=True):
                self.same(got, value)

    @both
    def test_the_id_of_a_record_is_exact(self, kind) -> None:
        server = self.start()
        id = 2**53 + 3
        with kind(server.url, server.token) as client:
            self.assertEqual(client.write([insert(id=id, n=1)]).inserted_ids, [id])
            change = {"op": "update", "collection": "things", "id": id, "record": {"n": 2}}
            self.same(client.dry_run([change]).records[0]["id"], id)
            client.write([change])
            self.assertEqual(len(client.history(collection="things", id=id).entries), 2)


if __name__ == "__main__":
    unittest.main()
