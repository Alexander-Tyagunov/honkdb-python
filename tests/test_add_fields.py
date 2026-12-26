"""New fields in a collection, and the members of an answer that the client does not know."""

from __future__ import annotations

import copy
import itertools
import json
import pickle
import unittest
from typing import Any

import lobsterdb
import programs
import test_keys_real
from support import MARKER, Attack, RealServer, answer, both, idle_of, result, silence

SETUP = json.loads((programs.PACKAGE / "conformance" / "setup.json").read_text("utf-8"))
NOTE = {"op": "add_fields", "collection": "orders", "fields": [{"name": "note", "type": "string"}]}
GIFT = NOTE | {"fields": [{"name": "gift", "type": "link products"}]}
SAVED = {"committed": True, "inserted_ids": []}
TRIED = {"committed": False, "dry_run": True, "records": [], "more": 0}
ADDED = {"collection": "orders", "field": "note", "filled": 0}


def refusal(status: int, code: str) -> bytes:
    return answer({"error": {"code": code, "message": MARKER}}, status)


def is_read(request: bytes) -> bool:
    return request.startswith((b"GET ", b"POST /v1/query "))


class AddFields(Attack):
    def shop(self) -> RealServer:
        """A server with collections and with a role of the database."""
        server = RealServer(*SETUP["options"])
        self.addCleanup(server.close)
        with lobsterdb.Client(server.url, server.token) as client:
            client.write(SETUP["changes"])
        return server

    @both
    def test_a_person_decides_about_the_roles(self, kind) -> None:
        server = self.shop()
        with kind(server.url, server.token) as client:
            [added] = client.dry_run([NOTE]).added_fields
            self.assertEqual((added.collection, added.field, added.filled), ("orders", "note", 0))
            self.assertEqual((added.visible_to_roles, added.writable_by_roles), (["own"], ["own"]))
            error = self.fails(lobsterdb.RolesCanUseError, lambda: client.write([NOTE]))
            self.assertIsInstance(error, lobsterdb.RequestError)
            self.assertEqual((error.code, error.status), ("roles_can_use", 409))
            self.assertIn("a person decides", str(error))
            self.assertNotIn("true", str(error).lower())
            again = self.fails(lobsterdb.RolesCanUseError, lambda: client.write([NOTE]))
            self.assertEqual(str(again), str(error))
            unknown = self.fails(
                lobsterdb.RequestError, lambda: client.query("orders | select note")
            )
            self.assertEqual(unknown.code, "unknown_name")

            saved = client.write([NOTE | {"roles_can_use": True, "fill": {"note": "old"}}])
            [added] = saved.added_fields
            self.assertGreater(added.filled, 0)
            # After a write, the server does not tell the roles. That is not the same as none.
            self.assertEqual((added.visible_to_roles, added.writable_by_roles), (None, None))
            self.assertEqual(saved.second_links, [])
            self.assertIn("note", client.query("orders").columns)
            self.assertEqual(client.query("orders | select note").rows[0], ["old"])

    @both
    def test_a_second_link(self, kind) -> None:
        server = self.shop()
        with kind(server.url, server.token) as client:
            link = lobsterdb.SecondLink("orders", "gift", "products", "has(orders.product)")
            self.assertEqual(client.dry_run([GIFT]).second_links, [link])
            saved = client.write([GIFT | {"roles_can_use": True}])
            self.assertEqual(saved.second_links, [link])
            self.assertEqual(client.write([{**NOTE, "roles_can_use": True}]).second_links, [])

    @both
    def test_a_repeated_answer_does_not_tell_them(self, kind) -> None:
        server = self.shop()
        relays = test_keys_real.KeysReal()
        relays.server = server
        self.addCleanup(relays.doCleanups)
        relay = relays.relay(relays.lost)
        change = GIFT | {"roles_can_use": True}
        with kind(relay.url, server.token, write_keys=True) as client:
            saved = client.write([change])
            self.assertTrue(saved.replayed)
            self.assertIsNone(saved.added_fields)
            self.assertIsNone(saved.second_links)
            self.assertIn("gift", client.query("orders").columns)
        relay = relays.relay(relays.lost)
        with kind(relay.url, server.token) as client:
            change = NOTE | {"roles_can_use": True}
            self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write([change]))
        self.assertEqual(len(relay.requests), 1)

    @both
    def test_new_fields_that_the_server_does_not_tell(self, kind) -> None:
        link = {"collection": "a", "field": "b", "target": "c", "use": "d"}
        links = [lobsterdb.SecondLink("a", "b", "c", "d")]
        for body, call in ((SAVED, "write"), (TRIED, "dry_run")):
            for change, members, added, second in (
                (NOTE, {}, None, None),
                (NOTE, {"second_links": [link]}, None, links),
                (NOTE, {"added_fields": [ADDED]}, 1, []),
                (NOTE, {"added_fields": []}, 0, []),
                ({"op": "undo", "change": 1}, {}, 0, []),
            ):
                server = self.false(answer(body | members))
                with kind(server.url, MARKER) as client:
                    got = getattr(client, call)([{"op": "keep_history"}, change])
                count = None if got.added_fields is None else len(got.added_fields)
                self.assertEqual((count, got.second_links), (added, second))

    @both
    def test_the_three_answers_about_roles(self, kind) -> None:
        cases: list[tuple[dict[str, Any], Any]] = [
            ({"visible_to_roles": ["a", "b"]}, ["a", "b"]),
            ({"visible_to_roles": []}, []),
            ({"visible_to_roles": True}, True),
            ({"visible_to_roles": False}, False),
            ({}, None),
        ]
        for more, wanted in cases:
            server = self.false(answer(TRIED | {"added_fields": [ADDED | more]}))
            with kind(server.url, MARKER) as client:
                [added] = client.dry_run([NOTE]).added_fields
            self.assertEqual(added.visible_to_roles, wanted)
            self.assertIs(type(added.visible_to_roles), type(wanted))
            self.assertIsNone(added.writable_by_roles)
        for wrong in (None, 1, "own", [1], [None], {}):
            fields = [ADDED | {"writable_by_roles": wrong}]
            server = self.false(answer(TRIED | {"added_fields": fields}))
            with kind(server.url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.dry_run([NOTE]))

    @both
    def test_the_client_never_adds_the_yes(self, kind) -> None:
        server = self.false(refusal(409, "roles_can_use"))
        with kind(server.url, MARKER) as client:
            for change, has_it in ((NOTE, False), (NOTE | {"roles_can_use": False}, True)):
                before = len(server.requests)
                for call in (client.dry_run, client.write, client.write):
                    self.fails(lobsterdb.RolesCanUseError, lambda c=call, x=change: c([x]))
                sent = server.requests[before:]
                self.assertEqual(len(sent), 3)
                for one in sent:
                    self.assertEqual(b"roles_can_use" in one, has_it)
                    self.assertNotIn(b'"roles_can_use":true', one)

    @both
    def test_a_lost_value_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        wrong: list[dict[str, Any]] = [
            {"fill": None},
            {"fill": {}},
            {"fill": {"note": None}},
            {"fill": {"a": 1, "note": None}},
            {"fill": [1]},
            {"fill": "note"},
            {"fields": []},
            {"fields": ()},
        ]
        with kind(server.url, MARKER) as client:
            for more in wrong:
                changes = [{"op": "delete", "collection": "orders", "id": 1}, NOTE | more]
                for call in (client.write, client.dry_run):
                    error = self.fails(lobsterdb.ConfigError, lambda c=call, x=changes: c(x))
                    self.assertIn("in change 2, fi", str(error))
        self.assertEqual(server.requests, [])


class Unknown(Attack):
    @both
    def test_no_member_goes_away_without_a_word(self, kind) -> None:
        new = {"new": {"deep": [1, MARKER, "1.50"]}}
        entry = ADDED | new
        link = {"collection": "a", "field": "b", "target": "c", "use": "d"} | new
        query = result([], columns=[]) | new
        query["stats"] |= new
        both_parts = {"added_fields": [entry], "second_links": [link]}
        cases = [
            (query, lambda c: c.query("x"), ("", "stats")),
            (SAVED | both_parts | new, lambda c: c.write([NOTE]), ("", "added", "links")),
            (TRIED | both_parts | new, lambda c: c.dry_run([NOTE]), ("", "added", "links")),
            ({"changes": [], "more": 0} | new, lambda c: c.history(), ("",)),
            ({"file": "a", "records": 1} | new, lambda c: c.backup(), ("",)),
            ({"version": "9"} | new, lambda c: c.info(), ("",)),
        ]
        for body, call, places in cases:
            server = self.false(answer(body))
            with kind(server.url, MARKER) as client:
                found = call(client)
            for place in places:
                part = {
                    "": lambda f: f,
                    "stats": lambda f: f.stats,
                    "added": lambda f: f.added_fields[0],
                    "links": lambda f: f.second_links[0],
                }[place](found)
                self.assertEqual(part.other, new, place)
            self.assertNotIn(MARKER, repr(found) + str(found))
            self.assertNotIn("new", repr(found))
            self.assertEqual(copy.deepcopy(found), found)
            self.assertEqual(pickle.loads(pickle.dumps(found)), found)

    @both
    def test_an_error_has_no_unknown_member(self, kind) -> None:
        # The answer has an error at another place.
        broken = TRIED | {"more": "x", MARKER: MARKER}
        server = self.false(answer(broken))
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ProtocolError, lambda: client.dry_run([NOTE]))
        many = SAVED | {"new": list(range(5000))}
        server = self.false(answer(many))
        with kind(server.url, MARKER, max_values=1000) as client:
            error = self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write([NOTE]))
            self.assertEqual(error.reason, "answer_too_large")
        deep: Any = 1
        for _ in range(140):
            deep = [deep]
        server = self.false(answer({"version": "1", "new": deep}))
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ProtocolError, client.info)

    @both
    def test_edit_sends_no_unknown_member(self, kind) -> None:
        read = result([["1", "5"]], "int", "int", columns=["id", "n"]) | {"new": "unknown"}
        server = self.false(lambda _, count: answer(read if count == 1 else SAVED))
        with kind(server.url, MARKER) as client:
            client.edit("things", 1, ["n"], lambda one: {"n": one["n"] + 1})
        self.assertIn(b'"expected":{"n":"5"}', server.requests[1])
        self.assertNotIn(b"unknown", server.requests[1])

    @both
    def test_an_unknown_code_of_a_write(self, kind) -> None:
        read = result([["1", "5"]], "int", "int", columns=["id", "n"])
        info = answer({"version": "9", "idempotency": {"seconds": 3600}})
        calls = {
            "write": lambda c: c.write([NOTE]),
            "upload": lambda c: c.upload_file("a", 1, "f", name="n", content=b""),
            "backup": lambda c: c.backup(),
            "edit": lambda c: c.edit("things", 1, ["n"], lambda _: runs.append(1) or {"n": 6}),
        }
        errors = [(status, "new_code") for status in (400, 401, 403, 408, 409, 413, 422, 429)]
        errors += [(500, "new_code"), (503, "new_code"), (507, "new_code")]
        for (status, code), has_keys in itertools.product(errors, (False, True)):
            for name, call in calls.items():

                def reply(request: bytes, _: int, bad=refusal(status, code)) -> bytes:
                    if b" /v1/query " in request:
                        return answer(read)
                    return info if request.startswith(b"GET") else bad

                runs: list[int] = []
                server = self.false(reply)
                with (
                    self.subTest(name, status=status, has_keys=has_keys),
                    kind(server.url, MARKER, write_keys=has_keys) as client,
                ):
                    error = self.fails(
                        lobsterdb.UnknownOutcomeError, lambda c=client, call=call: call(c)
                    )
                    self.assertEqual((error.reason, error.status), (code, status))
                    self.assertIn("does not know the code, so the write can be saved", str(error))
                    self.assertEqual(error.server_message().message, MARKER)
                    self.assertEqual(pickle.loads(pickle.dumps(error)).reason, code)
                    # No write goes out again, and the function of edit runs one time.
                    writes = [one for one in server.requests if not is_read(one)]
                    self.assertEqual((len(writes), len(runs)), (1, name == "edit"))

    @both
    def test_an_error_of_a_write_that_does_not_say_enough(self, kind) -> None:
        for status in (400, 401, 403, 404, 408, 409, 413, 429, 500, 503, 507):
            for code in ({}, {"code": 5}, {"code": "New Code"}, {"code": "internal"}):
                body = answer({"error": {"message": "x"} | code}, status)
                server = self.false(body)
                with self.subTest(status, code=code), kind(server.url, MARKER) as client:
                    error = self.fails(
                        lobsterdb.UnknownOutcomeError, lambda c=client: c.write([NOTE])
                    )
                    self.assertEqual(error.status, status)
                    self.assertNotIn("does not know", str(error))
                self.assertEqual(len(server.requests), 1)

    @both
    def test_an_unknown_code_without_a_write(self, kind) -> None:
        for call in (lambda c: c.query("things"), lambda c: c.dry_run([NOTE])):
            server = self.false(refusal(409, "new_code"))
            with kind(server.url, MARKER) as client:
                error = self.fails(lobsterdb.RequestError, lambda c=client, call=call: call(c))
                self.assertIs(type(error), lobsterdb.RequestError)
                self.assertEqual(error.code, "new_code")
                self.assertIsNone(error.detail)

    @both
    def test_an_unknown_code_after_a_lost_answer(self, kind) -> None:
        def reply(request: bytes, _: int) -> bytes | None:
            if request.startswith(b"GET /v1/info "):
                return answer({"version": "9", "idempotency": {"seconds": 3600}})
            is_first = sum(one.startswith(b"POST") for one in server.requests) == 1
            return None if is_first else refusal(409, "new_code")

        server = self.false(reply)
        with kind(server.url, MARKER, write_keys=True) as client:
            error = self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write([NOTE]))
        self.assertEqual(error.reason, "connection_failed")
        self.assertEqual(sum(one.startswith(b"POST") for one in server.requests), 2)

    @both
    def test_info(self, kind) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        with kind(server.url, server.token) as client:
            info = client.info()
            self.assertRegex(info.version, r"^[0-9]+\.[0-9]+\.[0-9]+")
            self.assertEqual(
                info.schema_changes, ["add_fields", "rename_field", "rename_collection"]
            )
            self.assertEqual(info.key_seconds, 3600)
            self.assertEqual(info.other["limits"]["file_bytes"], 25 << 20)
            self.assertEqual(len(idle_of(client)), 1)
        # An older server has only some of them, and a later one can have more operations.
        for body, wanted in (
            ({"version": "0.1.0"}, []),
            ({"version": "9", "schema_changes": ["add_fields", "x"]}, ["add_fields", "x"]),
        ):
            server = self.false(answer(body))
            with kind(server.url, MARKER) as client:
                info = client.info()
                self.assertEqual((info.schema_changes, info.key_seconds), (wanted, None))
        for wrong in ({}, {"version": 1}, {"version": "1", "schema_changes": "add_fields"}):
            server = self.false(answer(wrong))
            with kind(server.url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, client.info)

    @both
    def test_a_field_can_come_between_two_answers(self, kind) -> None:
        """The client keeps no columns and no types from an earlier answer."""
        rows = [
            result([["1", 1.5]], "int", "float", columns=["id", "a"]),
            result([[1.5, "1", "x"]], "float", "int", "planet", columns=["a", "id", "new"]),
            result([["7", {"b": 1}]], "int", "planet", columns=["a", "id"]),
        ]
        server = self.false(lambda _, count: answer(rows[count - 1]))
        with kind(server.url, MARKER) as client:
            found = [next(client.query("x").records()) for _ in rows]
        self.assertEqual(
            found, [{"id": 1, "a": 1.5}, {"a": 1.5, "id": 1, "new": "x"}, {"a": 7, "id": {"b": 1}}]
        )

    @both
    def test_a_new_header_of_the_server_keeps_the_connection(self, kind) -> None:
        for header, count in (("Lobster-New: 1", 1), ("X-New: 1", 2)):
            server = self.false(answer(result([[1]], "int"), 200, header))
            with kind(server.url, MARKER) as client:
                client.query("x")
                client.query("x")
            self.assertEqual(server.connections, count, header)


if __name__ == "__main__":
    unittest.main()
