"""The names in the query of ``edit``: each one is read as this field, or it is refused."""

from __future__ import annotations

import json
import unittest

import lobsterdb
from support import MARKER, Attack, RealServer, both

# Each control character and each white space of Unicode outside ASCII.
SPACES = [*range(0x80, 0xA1), 0x1680, *range(0x2000, 0x200B)]
SPACES += [0x2028, 0x2029, 0x202F, 0x205F, 0x3000]
# Their neighbours, and characters that look like a space or like nothing.
OTHERS = [0xA1, 0xAD, 0x167F, 0x1681, 0x180E, 0x1FFF, 0x200B, 0x200D, 0x2010, 0x2027, 0x202A]
OTHERS += [0x202E, 0x2030, 0x205E, 0x2060, 0x2FFF, 0x3001, 0xD7FF, 0xE000, 0xFEFF, 0xFF0C, 0x1F600]
SIGNS = [chr(one) for one in range(128) if not chr(one).isalnum() and one != ord("_")]
# A field can have each of these names. Some are words of the query language in another letter case.
# The last two look like such a word, but have a letter outside ASCII.
FIELDS = ["a", "b", "customer", "ID", "Id", "And", "OR", "In", "IN", "Contains", "Starts_With"]
FIELDS += ["Desc", "from", "select", "where", "as", "of", "agg", "count", "take", "Total", "total"]
FIELDS += ["_", "_1", "größe", "GRÖSSE", "名前", "x²", "İn", "nuſſ"]
FIELDS += ["é" * 50, "a" * 100, "constructor", "__proto__", "toString", "fal\u017fe", "\uff54rue"]
COLLECTIONS = ["Where", "As", "In", "Not", "True", "Null", "And", "ID", "größe", "fro\uff4d", "a"]
COLLECTIONS += ["\u017felect"]
REFUSED = ["not", "Not", "NOT", "true", "TRUE", "tRue", "false", "False", "null", "NULL"]


class Names(Attack):
    @both
    def test_these_names_send_nothing(self, kind) -> None:
        server = self.false(None)
        for_both = ["", "1a", "9", "a" * 101, "é" * 51, "a\ud800", "\udfff", None, 1, ["a"], b"a"]
        for_both += [f"a{sign}b" for sign in [*SIGNS, *map(chr, SPACES)]]
        for_both += [f"a{sign}" for sign in [*SIGNS, *map(chr, SPACES)]]
        with kind(server.url, MARKER) as client:
            calls = [("bills", ["n", name]) for name in [*for_both, "id", *REFUSED]]
            calls += [(name, ["n"]) for name in [*for_both, "select", "Select", "from", "FROM"]]
            for collection, fields in calls:
                with self.subTest(repr((collection, fields))):
                    self.fails(
                        lobsterdb.ConfigError,
                        lambda c=collection, f=fields: client.edit(c, 1, f, self.fail),
                    )
            twice = ["n", "s", "n"]
            self.fails(lobsterdb.ConfigError, lambda: client.edit("b", 1, twice, self.fail))
        self.assertEqual(server.connections, 0)


class RealNames(unittest.TestCase):
    def start(self) -> RealServer:
        server = RealServer()
        self.addCleanup(server.close)
        self.client = lobsterdb.Client(server.url, server.token)
        self.addCleanup(self.client.close)
        return server

    def create(self, collection: str, names: list[str]) -> None:
        """Makes a collection, and one record with another text in each field."""
        fields = [{"name": name, "type": "string"} for name in names]
        self.client.write(
            [{"op": "create_collection", "collection": collection, "fields": fields}]
        )
        record = {name: f"old {name}" for name in names}
        self.client.write([{"op": "insert", "collection": collection, "record": record}])

    def record(self, collection: str) -> dict[str, object]:
        # Without `select`, no name is in the query.
        found = self.client.query(f"{collection} | where id = 1")
        return dict(zip(found.columns, found.rows[0], strict=True))

    @both
    def test_each_field_is_read_and_written_exactly(self, kind) -> None:
        server = self.start()
        self.create("things", FIELDS)
        before = self.record("things")
        with kind(server.url, server.token) as client:
            for name in FIELDS:
                with self.subTest(name):
                    seen = []
                    client.edit(
                        "things", 1, [name], lambda one, n=name, s=seen: s.append(one) or {n: "new"}
                    )
                    self.assertEqual(seen, [{name: f"old {name}"}])
                    before[name] = "new"
                    self.assertEqual(self.record("things"), before)
            seen = []
            client.edit("things", 1, FIELDS, seen.append)
            self.assertEqual(seen, [dict.fromkeys(FIELDS, "new")])

    @both
    def test_each_collection_is_read_and_written_exactly(self, kind) -> None:
        server = self.start()
        for name in COLLECTIONS:
            self.create(name, ["s"])
        with kind(server.url, server.token) as client:
            for at, name in enumerate(COLLECTIONS):
                with self.subTest(name):
                    client.edit(name, 1, ["s"], lambda one: {"s": one["s"] + "!"})
                    found = [self.record(other)["s"] for other in COLLECTIONS]
                    expected = ["old s!"] * (at + 1) + ["old s"] * (len(COLLECTIONS) - at - 1)
                    self.assertEqual(found, expected)

    @both
    def test_the_server_refuses_all_other_signs(self, kind) -> None:
        server = self.start()
        self.create("things", ["a", "b"])
        with kind(server.url, server.token) as client:
            for sign in map(chr, OTHERS):
                for name in (f"a{sign}b", f"a{sign}", f"{sign}a"):
                    with self.subTest(json.dumps(name)):
                        for place in (("things", 1, [name]), (name, 1, ["a"])):
                            with self.assertRaises(lobsterdb.RequestError):
                                client.edit(*place, self.fail)


if __name__ == "__main__":
    unittest.main()
