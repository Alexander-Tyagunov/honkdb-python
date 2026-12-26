"""New names of fields and collections, the texts for a person, and a write without its answer."""

from __future__ import annotations

import copy
import itertools
import pickle
import re
from collections.abc import Callable
from typing import Any

import lobsterdb
from support import MARKER, Attack, answer, both, result, silence
from test_add_fields import SAVED, TRIED, is_read, refusal
from test_keys_real import INSERT, KeysReal, is_write

RENAME = {"op": "rename_field", "collection": "things", "field": "n", "to": "count"}
WHOLE = {"op": "rename_collection", "collection": "things", "to": "parts"}
LINE = {"collection": "a", "field": "b", "to": "c", "rules_changed": 1, "links_changed": 2}
READ = result([["1", "5"]], "int", "int", columns=["id", "n"])
INFO = answer({"version": "9", "idempotency": {"seconds": 3600}})
GONE = "saved_answer_unavailable"
NO_ANSWER = lobsterdb.SavedAnswerUnavailableError
TEXTS = ("outside", "older_versions", "reuse_risk")


def repeating(data: bytes) -> Callable[[bytes, int], bytes]:
    """A server that knows keys, and gives this answer to each write."""
    return lambda request, _: INFO if request.startswith(b"GET ") else data


class Names(Attack):
    @both
    def test_new_names(self, kind) -> None:
        for body, call in ((SAVED, "write"), (TRIED, "dry_run")):
            whole = {**LINE, "field": None, "rules": ["r"], "roles_not_changed": ["x"], "new": 1}
            server = self.false(answer(body | {"renamed": [LINE, whole]}))
            with kind(server.url, MARKER) as client:
                one, two = getattr(client, call)([RENAME, WHOLE]).renamed
            self.assertEqual(one, lobsterdb.Renamed("a", "b", "c", 1, 2, None, None))
            self.assertEqual(two, lobsterdb.Renamed("a", None, "c", 1, 2, ["r"], ["x"], {"new": 1}))

    @both
    def test_names_that_the_server_does_not_tell(self, kind) -> None:
        replayed = "Lobster-Replayed: yes"
        for body, call, header, change, wanted in (
            (SAVED, "write", "X-A: 1", RENAME, None),
            (SAVED, "write", "X-A: 1", WHOLE, None),
            (TRIED, "dry_run", "X-A: 1", RENAME, None),
            (SAVED, "write", replayed, INSERT[0], None),
            (SAVED, "write", "X-A: 1", INSERT[0], []),
            (TRIED, "dry_run", "X-A: 1", INSERT[0], []),
        ):
            server = self.false(repeating(answer(body, 200, header)))
            with kind(server.url, MARKER, write_keys=True) as client:
                got = getattr(client, call)([{"op": "keep_history"}, change])
            self.assertEqual(got.renamed, wanted)
            self.assertIs(got.schema_kept, None if header is replayed else False)

    @both
    def test_wrong_lines(self, kind) -> None:
        wrong: list[Any] = [
            {name: value for name, value in LINE.items() if name != left} for left in LINE
        ]
        wrong += [LINE | more for more in ({"field": 1}, {"rules": "x"}, {"rules": [1]})]
        wrong += [LINE | {"roles_not_changed": None}, LINE | {"links_changed": "2"}, 1]
        for line in wrong:
            for body, call, error in (
                (SAVED, "write", lobsterdb.UnknownOutcomeError),
                (TRIED, "dry_run", lobsterdb.ProtocolError),
            ):
                server = self.false(answer(body | {"renamed": [line]}))
                with self.subTest(line=line), kind(server.url, MARKER) as client:
                    self.fails(error, lambda c=client, n=call: getattr(c, n)([RENAME]))

    @both
    def test_texts_for_a_person(self, kind) -> None:
        more = {name: f"{MARKER} {name}" for name in TEXTS}
        tried = TRIED | more | {"roles_changed": ["own"], "schema_kept": True}
        saved = SAVED | {"note": MARKER, "schema_kept": True}
        with kind(self.false(answer(tried)).url, MARKER) as client:
            got = client.dry_run([RENAME])
        self.assertEqual({name: getattr(got, name) for name in TEXTS}, more)
        self.assertEqual((got.roles_changed, got.schema_kept), (["own"], True))
        with kind(self.false(answer(saved)).url, MARKER) as client:
            done = client.write([{"op": "undo", "change": 1}])
        self.assertEqual((done.note, done.schema_kept), (MARKER, True))
        server = self.false(repeating(answer(saved, 200, "Lobster-Replayed: yes")))
        with kind(server.url, MARKER, write_keys=True) as client:
            self.assertEqual(client.write([RENAME]).note, MARKER)
        for one in (got, done):
            self.assertEqual(one.other, {})
            self.assertNotIn(MARKER, repr(one) + str(one))
            self.assertEqual(copy.deepcopy(one), one)
            self.assertEqual(pickle.loads(pickle.dumps(one)), one)
        with kind(self.false(answer(TRIED)).url, MARKER) as client:
            got = client.dry_run([RENAME])
        self.assertEqual([getattr(got, name) for name in TEXTS], [None] * 3)
        self.assertEqual((got.roles_changed, got.schema_kept), (None, False))
        for name in (*TEXTS, "roles_changed", "schema_kept"):
            with kind(self.false(answer(TRIED | {name: 1, "x": MARKER})).url, MARKER) as client:
                self.fails(lobsterdb.ProtocolError, lambda c=client: c.dry_run([RENAME]))

    @both
    def test_the_client_never_adds_reuse_names(self, kind) -> None:
        for code, status in (("name_retired", 409), ("owner_only", 403)):
            server = self.false(refusal(status, code))
            with kind(server.url, MARKER) as client:
                for call in (client.dry_run, client.write, client.write):
                    error = self.fails(lobsterdb.LobsterError, lambda c=call: c([RENAME]))
                    self.assertEqual(error.code, code)
                    self.assertNotIn("reuse", str(error))
            self.assertEqual(len(server.requests), 3)
            self.assertNotIn(b"reuse_names", b"".join(server.requests))
        server = self.false(answer(SAVED | {"renamed": [LINE]}))
        with kind(server.url, MARKER) as client:
            client.write([RENAME | {"reuse_names": ("count",)}])
        self.assertIn(b'"reuse_names":["count"]', server.requests[0])

    @both
    def test_lost_names_are_not_sent(self, kind) -> None:
        server = self.false(silence)
        operations = ("rename_field", "rename_collection", "add_fields", "create_collection")
        wrong = (None, [], (), "count", True, {"count": 1}, ["count", None], [1])
        with kind(server.url, MARKER) as client:
            for name, value in itertools.product((*operations, "set_computed"), wrong):
                changes = [INSERT[0], {"op": name, "collection": "things", "reuse_names": value}]
                for call in (client.write, client.dry_run):
                    error = self.fails(lobsterdb.ConfigError, lambda c=call, x=changes: c(x))
                    self.assertIn("in change 2, reuse_names must be", str(error))
        self.assertEqual(server.requests, [])


class NoAnswer(Attack):
    def replies(self, *writes: bytes | None) -> Any:
        left = list(writes)

        def reply(request: bytes, _: int) -> bytes | None:
            if b" /v1/query " in request:
                return answer(READ)
            return INFO if request.startswith(b"GET ") else left.pop(0)

        return self.false(reply)

    @both
    def test_the_write_is_saved(self, kind) -> None:
        for lost in ((), (None,), (None, None)):
            runs: list[int] = []
            calls = {
                "write": lambda c: c.write(INSERT),
                "edit": lambda c, runs=runs: c.edit(
                    "things", 1, ["n"], lambda _: runs.append(1) or {"n": 6}
                ),
            }
            for name, call in calls.items():
                server = self.replies(*lost, refusal(409, GONE))
                with (
                    self.subTest(name, lost=len(lost)),
                    kind(server.url, MARKER, write_keys=True) as client,
                ):
                    error = self.fails(NO_ANSWER, lambda c=client, call=call: call(c))
                    self.assertEqual((error.code, error.status), (GONE, 409))
                    self.assertEqual(error.operation, name)
                    self.assertIn("the write is saved", str(error))
                    self.assertEqual(error.server_message().message, MARKER)
                    self.assertIs(type(pickle.loads(pickle.dumps(error))), NO_ANSWER)
                    # A program that catches one of these must not get it by accident.
                    for other in (lobsterdb.RequestError, lobsterdb.UnknownOutcomeError):
                        self.assertNotIsInstance(error, other)
                    writes = [one for one in server.requests if not is_read(one)]
                    keys = {re.search(rb"Idempotency-Key: (\S+)", one)[1] for one in writes}
                    self.assertEqual((len(writes), len(keys)), (len(lost) + 1, 1))
            self.assertEqual(len(runs), 1)

    @both
    def test_only_with_a_key_and_its_status(self, kind) -> None:
        good = refusal(409, GONE)
        other = answer({"error": {"code": GONE, "message": "x"}}, 409, is_lobster=False)
        odd = [refusal(status, GONE) for status in (400, 403, 410, 500, 503)]
        for has_keys, data in ((False, good), (True, other), *((True, one) for one in odd)):
            server = self.replies(data)
            with kind(server.url, MARKER, write_keys=has_keys) as client:
                error = self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.write(INSERT))
                self.assertEqual(error.reason, GONE)
            self.assertEqual(sum(map(is_write, server.requests)), 1)
        # A server without keys gets a write without one.
        plain = answer({"version": "1"})
        server = self.false(lambda one, _: plain if one.startswith(b"GET ") else good)
        with kind(server.url, MARKER, write_keys=True) as client:
            self.fails(lobsterdb.UnknownOutcomeError, lambda: client.write(INSERT))
        with kind(self.false(good).url, MARKER) as client:
            for call in (lambda: client.query("things"), lambda: client.dry_run(INSERT)):
                error = self.fails(lobsterdb.RequestError, call)
                self.assertIs(type(error), lobsterdb.RequestError)

    @both
    def test_the_other_new_codes(self, kind) -> None:
        for status, code, error_kind in (
            (400, "same_name", lobsterdb.RequestError),
            (403, "owner_only", lobsterdb.AuthError),
            (409, "name_retired", lobsterdb.RequestError),
            (422, "too_many_renames", lobsterdb.RequestError),
        ):
            for has_keys in (False, True):
                server = self.replies(refusal(status, code))
                with kind(server.url, MARKER, write_keys=has_keys) as client:
                    error = self.fails(error_kind, lambda c=client: c.write([RENAME]))
                    self.assertEqual((type(error), error.code), (error_kind, code))
            server = self.replies(None, refusal(status, code))
            with kind(server.url, MARKER, write_keys=True) as client:
                error = self.fails(
                    lobsterdb.UnknownOutcomeError, lambda c=client: c.write([RENAME])
                )
                self.assertNotIn(code, str(error))


class Real(KeysReal):
    """The same with a real server. After each lost answer, the test counts the records."""

    # The tests of the class above run in their own file.
    locals().update({name: None for name in vars(KeysReal) if name.startswith("test_")})

    def admin(self, *changes: dict[str, Any]) -> lobsterdb.WriteResult:
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            return client.write(changes)

    def rows(self, text: str) -> list[list[Any]]:
        with lobsterdb.Client(self.server.url, self.server.token) as client:
            return client.query(text).rows

    @both
    def test_a_rename(self, kind) -> None:
        self.setUp()
        with kind(self.server.url, self.server.token) as client:
            client.write(INSERT)
            tried = client.dry_run([RENAME, WHOLE])
            wanted = [
                lobsterdb.Renamed("things", "n", "count", 0, 0, []),
                lobsterdb.Renamed("things", None, "parts", 0, 0, []),
            ]
            self.assertEqual(tried.renamed, wanted)
            self.assertTrue(tried.outside and tried.older_versions)
            self.assertEqual(client.write([RENAME, WHOLE]).renamed, wanted)
            [newest] = client.history(limit=1).entries
            self.assertEqual(len(newest["renamed"]), 2)
            self.assertEqual(client.query("parts | select count").rows, [[1]])
            old = self.fails(lobsterdb.RequestError, lambda: client.query("things"))
            self.assertEqual(old.code, "unknown_name")
            field = {"op": "add_fields", "collection": "parts"}
            field["fields"] = [{"name": "n", "type": "int"}]
            error = self.fails(lobsterdb.RequestError, lambda: client.write([field]))
            self.assertEqual(error.code, "name_retired")

    @both
    def test_a_rename_between_a_lost_answer_and_the_repeat(self, kind) -> None:
        for change, text in ((RENAME, "things"), (WHOLE, "parts")):
            self.setUp()

            def lost(request: bytes, change=change) -> None:
                self.forward(request)
                self.admin(change)

            relay = self.relay(lost)
            with kind(relay.url, self.server.token, write_keys=True) as client:
                saved = client.write(INSERT)
            self.assertTrue(saved.replayed)
            self.assertEqual(saved.inserted_ids, [1])
            self.assertEqual(len(self.rows(text)), 1)

    @both
    def test_a_lost_answer_of_a_rename(self, kind) -> None:
        self.setUp()
        relay = self.relay(self.lost)
        with kind(relay.url, self.server.token, write_keys=True) as client:
            saved = client.write([RENAME])
        self.assertEqual((saved.replayed, saved.renamed), (True, None))
        self.assertEqual(self.rows("things | select count"), [])

    @both
    def test_a_right_that_goes_away_before_the_repeat(self, kind) -> None:
        roles = {"op": "set_roles", "roles": [{"name": "own", "rule": "read things; write things"}]}
        less = {"op": "set_roles", "roles": [{"name": "own", "rule": "read things"}]}
        gone = {"op": "set_roles", "roles": []}
        # Without the role, the token cannot ask about keys. So the client sends nothing again.
        lost_role = (lobsterdb.UnknownOutcomeError, 1)
        for name, change, (error, count) in (
            ("write", less, (NO_ANSWER, 2)),
            ("edit", less, (NO_ANSWER, 2)),
            ("write", gone, lost_role),
            ("edit", gone, lost_role),
        ):
            self.setUp()
            self.admin(INSERT[0], roles)
            token = self.server.add_token("own", "own")
            runs: list[int] = []

            def lost(request: bytes, change=change) -> None:
                self.forward(request)
                self.admin(change)

            relay = self.relay(lost)
            with kind(relay.url, token, write_keys=True) as client:
                calls = {
                    "write": lambda c=client: c.write(INSERT),
                    "edit": lambda c=client, runs=runs: c.edit(
                        "things", 1, ["n"], lambda one: runs.append(1) or {"n": one["n"] + 1}
                    ),
                }
                self.fails(error, calls[name])
            self.assertEqual(sum(map(is_write, relay.requests)), count)
            wanted = [[1], [1]] if name == "write" else [[2]]
            self.assertEqual(self.rows("things | select n"), wanted)
            self.assertEqual(len(runs), name == "edit")

    @both
    def test_undo_and_purge(self, kind) -> None:
        self.setUp()
        with kind(self.server.url, self.server.token) as client:
            client.write(INSERT)
            field = {"op": "add_fields", "collection": "things"}
            field["fields"] = [{"name": "m", "type": "int"}]
            both_of = [field, {"op": "insert", "collection": "things", "record": {"n": 2}}]
            change = client.write(both_of).change
            undo = [{"op": "undo", "change": change}]
            self.assertIs(client.dry_run(undo).schema_kept, True)
            self.assertIs(client.write(undo).schema_kept, True)
            self.assertIn("m", client.query("things").columns)
            purge = [{"op": "purge", "collection": "things", "id": 1}]
            self.assertTrue(client.write(purge).note)


if __name__ == "__main__":
    import unittest

    unittest.main()
