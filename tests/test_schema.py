"""The schema: its members, what is private, and the three states of the history."""

from __future__ import annotations

import copy
import unittest

import lobsterdb
from support import MARKER, Attack, RealServer, answer, both

FIELD = {"name": "status", "type": "choice", "indexed": True, "required": True, "unique": False}
MORE = {"choices": ["draft", "sent"], "default": "draft", "default_expression": "x()", "auto": "a"}
COLLECTION = {
    "name": "bills",
    "access": "write",
    "is_filtered": False,
    "count": 1200,
    "fields": [FIELD | MORE, FIELD],
    "computed": [{"name": "overdue", "type": "bool", "expression": 'status = "sent"'}],
    "checks": [{"condition": "total >= 0", "message": "not negative"}, {"condition": "x"}],
    "unique_together": [["customer", "month"]],
}
PLAIN = {"name": "notes", "access": "read", "memory": True, "is_filtered": True, "count": None}
PLAIN |= {"fields": [], "computed": []}
CALLER = {"name": "website", "role": "write", "database_role": None, "can_remember": True}
SCHEMA = {
    "version": "5f2c9a0e1b7d4c38",
    "zone": "Europe/Berlin",
    "history": {"days": 90},
    "caller": CALLER,
    "collections": [COLLECTION, PLAIN],
}


def without(place: tuple, name: str) -> dict:
    found = copy.deepcopy(SCHEMA)
    one = found
    for at in place:
        one = one[at]
    del one[name]
    return found


class Schema(Attack):
    def ask(self, kind, body: object) -> lobsterdb.Schema:
        server = self.false(answer(body))
        with kind(server.url, MARKER) as client:
            found = client.schema()
        [request] = server.requests
        self.assertTrue(request.startswith(b"GET /v1/schema HTTP/1.1\r\n"))
        return found

    @both
    def test_all_members(self, kind) -> None:
        found = self.ask(kind, SCHEMA)
        self.assertEqual((found.version, found.zone), (SCHEMA["version"], "Europe/Berlin"))
        self.assertEqual((found.caller.name, found.caller.role), ("website", "write"))
        self.assertEqual((found.caller.database_role, found.caller.can_remember), (None, True))
        bills, notes = found.collections
        self.assertEqual((bills.name, bills.access, bills.count), ("bills", "write", 1200))
        self.assertEqual((bills.memory, bills.is_filtered), (False, False))
        first, second = bills.fields
        self.assertEqual({name: getattr(first, name) for name in FIELD | MORE}, FIELD | MORE)
        self.assertEqual({name: getattr(second, name) for name in FIELD}, FIELD)
        self.assertEqual([getattr(second, name) for name in MORE], [[], None, None, None])
        [computed] = bills.computed
        self.assertEqual((computed.name, computed.type), ("overdue", "bool"))
        self.assertEqual([one.message for one in bills.checks], ["not negative", None])
        self.assertEqual(bills.unique_together, [["customer", "month"]])
        self.assertEqual((notes.memory, notes.is_filtered, notes.count), (True, True, None))
        self.assertEqual((notes.checks, notes.unique_together), ([], []))

    @both
    def test_the_states_of_the_history(self, kind) -> None:
        for body, is_told, days in (
            (SCHEMA, True, 90),
            (SCHEMA | {"history": {"days": None}}, True, None),
        ):
            found = self.ask(kind, body)
            self.assertEqual((found.is_history_told, found.history.days), (is_told, days))
        for body, is_told in ((SCHEMA | {"history": None}, True), (without((), "history"), False)):
            found = self.ask(kind, body)
            self.assertEqual((found.is_history_told, found.history), (is_told, None))

    @both
    def test_a_missing_member(self, kind) -> None:
        bills = ("collections", 0)
        needed = [((), name) for name in ("version", "zone", "caller", "collections")]
        needed += [(("caller",), name) for name in ("name", "role", "database_role")]
        needed += [(("history",), "days")]
        names = ("name", "access", "is_filtered", "count", "fields", "computed")
        needed += [(bills, name) for name in names]
        needed += [((*bills, "fields", 0), name) for name in FIELD]
        needed += [((*bills, "computed", 0), name) for name in ("name", "type", "expression")]
        needed += [((*bills, "checks", 0), "condition")]
        for place, name in needed:
            with self.subTest(place=place, name=name):
                self.fails(
                    lobsterdb.ProtocolError, lambda p=place, n=name: self.ask(kind, without(p, n))
                )

    @both
    def test_wrong_and_new_members(self, kind) -> None:
        for change in (
            {"count": -1},
            {"count": True},
            {"unique_together": [[1]]},
            {"unique_together": ["a"]},
            {"checks": None},
            {"access": None},
            {"memory": None},
        ):
            body = SCHEMA | {"collections": [COLLECTION | change]}
            self.fails(lobsterdb.ProtocolError, lambda b=body: self.ask(kind, b))
        found = self.ask(kind, SCHEMA | {"later": 1, "collections": [PLAIN | {"new": "a"}]})
        self.assertEqual((found.other, found.collections[0].other), ({"later": 1}, {"new": "a"}))

    @both
    def test_a_default_of_the_type_json(self, kind) -> None:
        body = b'{"version":"1","zone":"UTC","caller":{"name":"a","role":"read",'
        body += b'"database_role":null},"collections":[{"name":"a","access":"read",'
        body += b'"is_filtered":false,"count":1,"computed":[],"fields":[{"name":"j","type":"json",'
        body += b'"indexed":false,"required":false,"unique":false,"default":{"a":1,"a":1.5}%s}]}]}'
        found = self.ask(kind, body % b"")
        self.assertEqual(found.collections[0].fields[0].default, {"a": 1.5})
        error = self.fails(
            lobsterdb.ProtocolError, lambda: self.ask(kind, body % b',"auto":"a","auto":"b"')
        )
        self.assertEqual(error.code, "repeated_name")

    @both
    def test_nothing_private_in_repr(self, kind) -> None:
        found = self.ask(kind, SCHEMA)
        parts = [found, found.caller, *found.collections, *found.collections[0].fields]
        parts += [*found.collections[0].computed, *found.collections[0].checks]
        text = "".join(map(repr, parts))
        for word in ("bills", "status", "draft", "sent", "overdue", "total", "customer", "website"):
            self.assertNotIn(word, text)


class RealSchema(unittest.TestCase):
    @both
    def test_with_a_real_server(self, kind) -> None:
        server = RealServer(content="demo")
        self.addCleanup(server.close)
        with kind(server.url, server.token) as client:
            found = client.schema()
            self.assertEqual(found.caller.role, "admin")
            self.assertTrue(found.is_history_told)
            names = {one.name for one in found.collections}
            self.assertLessEqual({"customers", "orders"}, names)
            self.assertEqual(client.schema(), found)
            client.write([{"op": "create_collection", "collection": "more", "fields": []}])
            self.assertNotEqual(client.schema().version, found.version)


if __name__ == "__main__":
    unittest.main()
