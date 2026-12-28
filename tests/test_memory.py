"""The memory for agents, with false servers and with a real one."""

from __future__ import annotations

import copy
import datetime
import json
import pickle
import traceback
import unittest
from typing import Any

import honkdb
from honkdb import Vector
from support import MARKER, Attack, RealServer, answer, both, silence

SAVED = {"committed": True, "inserted_ids": [], "change": 5}
TRIED = {"committed": False, "dry_run": True, "records": [], "more": 0}
KEPT = {"id": "12", "version": 1, "changed": True}
NOTE = {
    "id": "12",
    "topic": "delivery",
    "text": "x",
    "by": "agent",
    "role": "write",
    "version": 3,
    "created": "2027-01-02T03:04:05Z",
    "updated": "2027-01-03T03:04:05Z",
}
MORE = {"also": "a", "about": "orders 7", "space": "s", "source": "mail", "until": "2027-02-01"}
FOUND = {"notes": [NOTE], "more": 0, "from_others": 0}
REMEMBER = {"op": "remember", "topic": "delivery", "text": "x"}
INFO = answer({"version": "9", "idempotency": {"seconds": 3600}, "memory": True})


def refusal(status: int, code: str) -> bytes:
    return answer({"error": {"code": code, "message": MARKER}}, status)


def body_of(request: bytes) -> Any:
    return json.loads(request.partition(b"\r\n\r\n")[2])


class Memory(Attack):
    @both
    def test_the_requests(self, kind) -> None:
        def reply(request: bytes, _: int) -> bytes:
            is_note = b'"op":"remember"' in request
            return answer(SAVED | ({"notes": [KEPT]} if is_note else {}))

        server = self.false(reply)
        with kind(server.url, MARKER) as client:
            client.remember("delivery", "x")
            client.remember(
                "delivery",
                "x",
                **MORE | {"until": datetime.date(2027, 2, 1)},
                pinned=False,
                links=(12, 13),
                vector=Vector("m", (1, -0.5)),
                replaces=3,
                record=7,
                cites=("orders/17",),
                reason="why",
            )
            self.assertIsNone(client.forget(12, 3, reason="old"))
            client.write([{"op": "create_memory", "collection": "memory"}])
        vector = {"model": "m", "values": [1, -0.5]}
        full = REMEMBER | MORE | {"pinned": False, "replaces": 3}
        full |= {"links": [12, 13], "vector": vector, "record": 7, "cites": ["orders/17"]}
        self.assertEqual(
            [body_of(request) for request in server.requests],
            [
                {"changes": [REMEMBER]},
                {"changes": [full], "reason": "why"},
                {"changes": [{"op": "forget", "id": 12, "version": 3}], "reason": "old"},
                {"changes": [{"op": "create_memory", "collection": "memory"}]},
            ],
        )
        self.assertTrue(all(one.startswith(b"POST /v1/write ") for one in server.requests))

        server = self.false(answer(FOUND))
        filters = {"topic": "t", "about": "a", "space": "s", "pinned": False}
        filters |= {"from_others": True, "limit": 5000, "max_bytes": 1 << 40}
        filters |= {"record": 7, "ids": [1, 2], "steps": True}
        with kind(server.url, MARKER) as client:
            client.recall()
            client.recall("words", vector=Vector("m", [1, -0.5]), **filters)
        self.assertEqual(body_of(server.requests[0]), {})
        # The server cuts the limits, and not the client.
        self.assertEqual(body_of(server.requests[1]), {"text": "words", "vector": vector} | filters)
        self.assertTrue(all(one.startswith(b"POST /v1/recall ") for one in server.requests))

    @both
    def test_the_answer_to_remember(self, kind) -> None:
        server = self.false(answer(SAVED | {"notes": [KEPT | {"new": MARKER}]}))
        with kind(server.url, MARKER) as client:
            note = client.remember("delivery", "x")
        self.assertEqual((note.id, note.version, note.changed), (12, 1, True))
        self.assertEqual(note.other, {"new": MARKER})
        self.assertNotIn(MARKER, repr(note))
        wrong: list[Any] = [{}, {"notes": None}, {"notes": []}, {"notes": [KEPT, KEPT]}]
        wrong += [{"notes": [KEPT | {"id": id}]} for id in (None, "0", 12, "012", "-1", "")]
        wrong += [{"notes": [KEPT | {"version": one}]} for one in (0, -1, None, "1", True, 1.5)]
        wrong += [{"notes": [KEPT | {"changed": one}]} for one in (None, 1, "true")]
        wrong += [{"notes": [KEPT], "committed": False}]
        for name in KEPT:
            wrong.append({"notes": [{key: KEPT[key] for key in KEPT if key != name}]})
        for members in wrong:
            server = self.false(answer(SAVED | members))
            with self.subTest(members), kind(server.url, MARKER) as client:
                error = self.fails(
                    honkdb.UnknownOutcomeError, lambda c=client: c.remember("delivery", "x")
                )
                self.assertEqual(error.operation, "remember")
            self.assertEqual(len(server.requests), 1)

    @both
    def test_a_false_repeated_answer_to_remember(self, kind) -> None:
        for members in ({}, {"notes": []}, {"notes": None}):
            for has_keys in (False, True):
                server = self.false(answer(SAVED | members, 200, "Honk-Replayed: yes"))
                with kind(server.url, MARKER, write_keys=has_keys) as client:
                    self.fails(
                        honkdb.UnknownOutcomeError, lambda c=client: c.remember("a", "x")
                    )
                self.assertEqual(len(server.requests), 1)

    @both
    def test_notes_in_a_write_and_a_dry_run(self, kind) -> None:
        other = {"op": "delete", "collection": "a", "id": 1}
        second = {"id": "13", "version": 2, "changed": False}
        new = KEPT | {"id": None}
        for body, call in ((SAVED, "write"), (TRIED, "dry_run")):
            is_write = call == "write"
            error = honkdb.UnknownOutcomeError if is_write else honkdb.ProtocolError
            cases: list[tuple[list[Any], Any, Any]] = [
                ([REMEMBER, other, REMEMBER], [KEPT, second], [12, 13]),
                ([other], None, []),
                ([other], [], []),
                # The write can be saved, so a missing member is not an error.
                ([REMEMBER], None, None),
                ([REMEMBER], [], error),
                ([REMEMBER], [KEPT, second], error),
                ([REMEMBER, REMEMBER], [KEPT], error),
                ([other], [KEPT], error),
                ([REMEMBER], [KEPT | {"id": "0"}], error),
                ([REMEMBER], [new], error if is_write else [None]),
            ]
            for changes, notes, wanted in cases:
                members = {} if notes is None else {"notes": notes}
                server = self.false(answer(body | members))
                with self.subTest(call, notes=notes), kind(server.url, MARKER) as client:
                    if wanted is error:
                        self.fails(error, lambda c=client, x=changes: getattr(c, call)(x))
                        continue
                    found = getattr(client, call)(changes).notes
                    self.assertEqual(found and [note.id for note in found], wanted)

    @both
    def test_remember_never_has_a_key_and_goes_out_one_time(self, kind) -> None:
        cut = answer(SAVED | {"notes": [KEPT]})[:-5]
        for data in (None, cut, answer({}, 502), refusal(500, "internal"), refusal(409, "new")):
            for keys in (False, True):
                extra = (lambda one: one.close()) if data is cut else None
                server = self.false(lambda *_, data=data: data, extra=extra)
                with kind(server.url, MARKER, write_keys=keys, retries=5) as client:
                    self.fails(
                        honkdb.UnknownOutcomeError, lambda c=client: c.remember("a", "b")
                    )
                # There is also no question about keys before it.
                self.assertEqual(len(server.requests), 1)
                self.assertNotIn(b"Idempotency-Key", server.requests[0])

    @both
    def test_forget_and_a_mixed_write_follow_the_rules_of_a_write(self, kind) -> None:
        calls = {
            "forget": lambda c: c.forget(12, 3),
            "write": lambda c: c.write([REMEMBER, {"op": "forget", "id": 1, "version": 1}]),
        }
        for name, call in calls.items():
            server = self.false(silence)
            with kind(server.url, MARKER, retries=5) as client:
                error = self.fails(
                    honkdb.UnknownOutcomeError, lambda c=client, call=call: call(c)
                )
            self.assertEqual((error.operation, len(server.requests)), (name, 1))

            def reply(request: bytes, _: int) -> bytes | None:
                if request.startswith(b"GET /v1/info "):
                    return INFO
                is_first = sum(b"POST" in one for one in server.requests) == 1
                return None if is_first else answer(SAVED, 200, "Honk-Replayed: yes")

            server = self.false(reply)
            with kind(server.url, MARKER, write_keys=True) as client:
                found = call(client)
            writes = [one for one in server.requests if one.startswith(b"POST")]
            self.assertEqual(len(writes), 2)
            self.assertEqual(sum(b"\r\nIdempotency-Key: " in one for one in writes), 2)
            if name == "write":
                self.assertEqual((found.replayed, found.notes), (True, None))

    @both
    def test_the_errors(self, kind) -> None:
        cases = [
            (409, "note_exists", honkdb.NoteExistsError),
            (409, "record_changed", honkdb.RecordChangedError),
            (403, "not_allowed", honkdb.AuthError),
            (404, "record_not_found", honkdb.RequestError),
        ]
        for status, code, wanted in cases:
            server = self.false(refusal(status, code))
            with kind(server.url, MARKER) as client:
                for call in (
                    lambda c=client: c.remember("delivery", "x"),
                    lambda c=client: c.forget(1, 1),
                    lambda c=client: c.write([REMEMBER]),
                    lambda c=client: c.dry_run([REMEMBER]),
                ):
                    error = self.fails(wanted, call)
                    self.assertIs(type(error), wanted)
                    self.assertEqual((error.code, error.status), (code, status))
            self.assertEqual(len(server.requests), 4)
        self.assertTrue(issubclass(honkdb.NoteExistsError, honkdb.RequestError))
        # Only the answer with both, the status and the code, has this class.
        with kind(self.false(refusal(400, "note_exists")).url, MARKER) as client:
            error = self.fails(honkdb.RequestError, lambda: client.dry_run([REMEMBER]))
            self.assertIs(type(error), honkdb.RequestError)

    @both
    def test_a_wrong_version_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        place = {"op": "forget", "id": 1}
        wrong: tuple[Any, ...] = (None, True, "3", 0, -1, 1.0, 1 << 63, [1])
        with kind(server.url, MARKER) as client:
            for id in (None, 0, "1", True):
                self.fails(honkdb.ConfigError, lambda i=id: client.forget(i, 1))
            for version in wrong:
                error = self.fails(honkdb.ConfigError, lambda v=version: client.forget(1, v))
                self.assertIn("version must be the number that recall gave", str(error))
                error = self.fails(
                    honkdb.ConfigError, lambda v=version: client.remember("a", "b", replaces=v)
                )
                self.assertIn("replaces must be the version that recall gave", str(error))
            changes = [(place, "version")]
            changes += [(place | {"version": one}, "version") for one in wrong]
            changes += [(REMEMBER | {"replaces": one}, "replaces") for one in wrong]
            for change, name in changes:
                for call in (client.write, client.dry_run):
                    error = self.fails(
                        honkdb.ConfigError, lambda c=call, x=change: c([REMEMBER, x])
                    )
                    self.assertIn(f"in change 2, {name} must be the", str(error))
        self.assertEqual(server.requests, [])

        largest = (1 << 63) - 1
        server = self.false(answer(SAVED))
        with kind(server.url, MARKER) as client:
            client.forget(1, largest)
            client.write([place | {"version": largest}])
        for request in server.requests:
            self.assertEqual(body_of(request), {"changes": [place | {"version": largest}]})

    @both
    def test_a_lost_option_of_a_note_is_not_sent(self, kind) -> None:
        server = self.false(answer(SAVED | {"notes": [KEPT]}))
        with kind(server.url, MARKER) as client:
            for name in (*MORE, "pinned", "replaces", "links", "vector", "record", "cites"):
                lost: dict[str, Any] = {name: None}
                changes = [REMEMBER | lost]
                error = self.fails(
                    honkdb.ConfigError, lambda x=lost: client.remember("a", "b", **x)
                )
                self.assertRegex(str(error), f": {name} must")
                for call in (client.write, client.dry_run):
                    error = self.fails(honkdb.ConfigError, lambda c=call, x=changes: c(x))
                    self.assertIn(f"in change 1, {name} must", str(error))
            self.assertEqual(server.requests, [])
            # The same words in another operation are fields of the program.
            record = dict.fromkeys(MORE)
            client.remember("a", "b")
        self.assertEqual(len(server.requests), 1)
        server = self.false(answer(SAVED))
        with kind(server.url, MARKER) as client:
            client.write([{"op": "insert", "collection": "a", "record": record}])
        self.assertEqual(body_of(server.requests[0])["changes"][0]["record"], record)

    @both
    def test_wrong_links_and_vectors_are_not_sent(self, kind) -> None:
        wrong_links: list[Any] = [12, "12", {12}, {"a": 1}, [0], ["0"], [-1], ["01"], [None]]
        wrong_links += [[True], [1.0], [1 << 63], [[1]]]
        nan, infinite = float("nan"), float("inf")
        values: list[Any] = [[], (), None, 1, "12", {"a": 1}, [nan], [1, infinite], [-infinite]]
        values += [["1"], [None], [True], [[1]], b"12", memoryview(b"12"), range(3)]
        vectors = [Vector("m", one) for one in values]
        models: list[Any] = ["", " ", None, 1]
        vectors += [Vector(one, [1]) for one in models]
        not_vectors: list[Any] = [[1.0], "m", {"model": "m", "values": [1]}, 1, ("m", [1])]
        raw = [{"model": one.model, "values": one.values} for one in vectors]
        raw += [{}, {"model": "m"}, {"values": [1]}, {"model": "m", "values": [1], "x": 1}]
        raw += [[1.0], "m", 1]
        server = self.false(answer(SAVED | {"notes": [KEPT]}))
        with kind(server.url, MARKER) as client:
            for links in wrong_links:
                self.fails(
                    honkdb.ConfigError, lambda x=links: client.remember("a", "b", links=x)
                )
                for call in (client.write, client.dry_run):
                    changes = [REMEMBER | {"links": links}]
                    self.fails(honkdb.ConfigError, lambda c=call, x=changes: c(x))
            for vector in vectors + not_vectors:
                self.fails(
                    honkdb.ConfigError, lambda x=vector: client.remember("a", "b", vector=x)
                )
                self.fails(honkdb.ConfigError, lambda x=vector: client.recall("a", vector=x))
            for vector in raw:
                for call in (client.write, client.dry_run):
                    changes = [REMEMBER | {"vector": vector}]
                    self.fails(honkdb.ConfigError, lambda c=call, x=changes: c(x))
            self.assertEqual(server.requests, [])
            client.remember("delivery", "x", links=[])
        self.assertEqual(body_of(server.requests[0])["changes"], [REMEMBER | {"links": []}])
        self.assertEqual(repr(Vector("m", [0.25])), "Vector(model='m')")

    @both
    def test_a_wrong_record_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        records: list[Any] = [0, "0", -1, "01", True, 1.0, 1 << 63, [1], "orders/17", {}]
        cites: list[Any] = ["orders/17", {"a/1"}, {}, [1], [None], [""], [" "]]
        ids: list[Any] = [[], (), 1, "1", {1}, [0], [None], ["01"], [1.0], [True], [1 << 63]]
        with kind(server.url, MARKER) as client:
            for more in [{"record": one} for one in records] + [{"cites": one} for one in cites]:
                self.fails(honkdb.ConfigError, lambda x=more: client.remember("a", "b", **x))
                for call in (client.write, client.dry_run):
                    changes = [REMEMBER | more]
                    self.fails(honkdb.ConfigError, lambda c=call, x=changes: c(x))
            for record in records:
                self.fails(
                    honkdb.ConfigError, lambda x=record: client.recall(about="c", record=x)
                )
            for one in ids:
                self.fails(honkdb.ConfigError, lambda x=one: client.recall(ids=x))
        self.assertEqual(server.requests, [])

    @both
    def test_a_used_connection_that_breaks(self, kind) -> None:
        for keys in (False, True):
            server = self.false(lambda _, count: answer(FOUND) if count == 1 else None)
            with kind(server.url, MARKER, write_keys=keys, retries=5) as client:
                client.recall()
                self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.remember("a", "b"))
            self.assertEqual((server.connections, len(server.requests)), (1, 2))

    @both
    def test_no_part_of_a_note_is_in_an_error(self, kind) -> None:
        private = "PRIVATE-NOTE"
        parts = dict.fromkeys(MORE, private)
        change = REMEMBER | parts | {"topic": private, "text": private}
        wrong = Vector("m", [private])  # type: ignore[list-item]
        lost = {"model": "m", "values": [private]}
        told = {"notes": [KEPT | {"id": private}]}
        replies = [
            None,
            refusal(409, "note_exists"),
            refusal(409, "record_changed"),
            refusal(400, "invalid_value"),
            refusal(500, "internal"),
            refusal(409, "new_code"),
            answer(SAVED | told),
            answer({"notes": [NOTE | {"text": private, "by": [private]}]}),
        ]
        for reply in replies:
            server = self.false(lambda *_, reply=reply: reply)
            with kind(server.url, MARKER, retries=0) as client:
                for call in (
                    lambda c=client: c.remember(private, private, **parts, reason=private),
                    lambda c=client: c.remember(private, private, **parts, replaces=0),
                    lambda c=client: c.write([change], reason=private),
                    lambda c=client: c.dry_run([change]),
                    lambda c=client: c.write([change | {"replaces": private}]),
                    lambda c=client: c.recall(private, topic=private, about=private),
                    lambda c=client: c.recall(private, topic=private, space=None),
                    lambda c=client: c.recall(private, vector=wrong),
                    lambda c=client: c.remember(private, private, vector=wrong),
                    lambda c=client: c.remember(private, private, links=[private]),
                    lambda c=client: c.write([change | {"vector": lost}]),
                    lambda c=client: c.write([change | {"links": [private]}]),
                ):
                    try:
                        error: Any = call()
                    except honkdb.HonkError as caught:
                        error = caught
                    self.assertIsInstance(error, honkdb.HonkError)
                    # Without the variables of the program, as a log has it.
                    shown = "".join(traceback.format_exception(error))
                    shown += repr(error) + str(error) + repr(vars(error))
                    self.assertNotIn(private, shown)


class Recall(Attack):
    @both
    def test_a_note(self, kind) -> None:
        full = NOTE | MORE | {"pinned": True, "new": {"deep": [MARKER]}}
        full |= {"links": ["7", "9007199254740993"], "record": "9007199254740993"}
        full |= {"cites": ["orders/17", "orders/18"]}
        body = {"notes": [NOTE, full], "more": 4, "from_others": 2, "new": MARKER}
        with kind(self.false(answer(body)).url, MARKER) as client:
            found = client.recall("x")
        short, long = found.notes
        self.assertEqual((found.more, found.from_others), (4, 2))
        self.assertEqual((short.id, short.version, short.pinned), (12, 3, False))
        for name in ("topic", "text", "by", "role", "created", "updated"):
            self.assertEqual(getattr(short, name), NOTE[name])
        for name, value in MORE.items():
            self.assertIsNone(getattr(short, name))
            self.assertEqual(getattr(long, name), value)
        self.assertIs(long.pinned, True)
        self.assertEqual((short.links, long.links), ([], [7, 9007199254740993]))
        self.assertEqual((short.record, long.record), (None, 9007199254740993))
        self.assertEqual((short.cites, long.cites), ([], ["orders/17", "orders/18"]))
        self.assertEqual(long.other, {"new": {"deep": [MARKER]}})
        self.assertEqual(found.other, {"new": MARKER})
        self.assertEqual(copy.deepcopy(found), found)
        self.assertEqual(pickle.loads(pickle.dumps(found)), found)

    @both
    def test_the_steps(self, kind) -> None:
        steps: list[Any] = [
            {"record": "orders/17", "by": "start"},
            {"record": "customers/3", "by": "data", "from": 0},
            {"note": "9007199254740993", "by": "words", "from": 1, "score": 4.21},
            {"note": "5", "by": "a later way", "score": 0, "new": MARKER},
        ]
        with kind(self.false(answer(FOUND | {"steps": steps})).url, MARKER) as client:
            found = client.recall(steps=True)
        self.assertEqual(
            [(one.note, one.record, one.by, one.from_step, one.score) for one in found.steps],
            [
                (None, "orders/17", "start", None, None),
                (None, "customers/3", "data", 0, None),
                (9007199254740993, None, "words", 1, 4.21),
                (5, None, "a later way", None, 0.0),
            ],
        )
        self.assertEqual(found.steps[3].other, {"new": MARKER})
        self.assertNotIn(MARKER, repr(found) + repr(found.steps))
        self.assertEqual(copy.deepcopy(found), found)
        # The server leaves out an empty list.
        with kind(self.false(answer(FOUND)).url, MARKER) as client:
            self.assertEqual(client.recall(steps=True).steps, [])
        start = steps[0]
        wrong: list[Any] = [None, {"by": "start"}, start | {"note": "1"}, {"record": "a/1"}]
        wrong += [{"record": 1, "by": "x"}, {"note": 1, "by": "x"}, {"note": "0", "by": "x"}]
        wrong += [start | {"by": None}, start | {"score": "1"}, start | {"score": True}]
        # A program follows the steps back, so this must come to an end.
        wrong += [start | {"from": one} for one in (1, 2, -1, None, "0", True)]
        for one in wrong:
            server = self.false(answer(FOUND | {"steps": [start, one]}))
            with self.subTest(one), kind(server.url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.recall(steps=True))
        body = json.dumps(FOUND | {"steps": [start | {"score": MARKER}]}).encode()
        for score in (b"1e999", b"-1e999", b"9" * 400):
            server = self.false(answer(body.replace(json.dumps(MARKER).encode(), score)))
            with self.subTest(score), kind(server.url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.recall(steps=True))
        with kind(self.false(answer(FOUND | {"steps": [start] * 10_000})).url, MARKER) as client:
            self.assertEqual(len(client.recall(steps=True).steps), 10_000)
        with kind(self.false(answer(FOUND | {"steps": [start] * 10_001})).url, MARKER) as client:
            error = self.fails(honkdb.ProtocolError, lambda: client.recall(steps=True))
        self.assertEqual(error.code, "answer_too_large")
        self.assertIn("too many steps for this client (limit 10,000)", str(error))

    @both
    def test_a_note_without_its_writer_is_not_valid(self, kind) -> None:
        wrong: list[Any] = []
        for name in NOTE:
            wrong.append({key: NOTE[key] for key in NOTE if key != name})
            wrong += [NOTE | {name: value} for value in (None, 1.5, [], {}, True)]
        wrong += [NOTE | {name: value} for name in MORE for value in (None, 1, [])]
        wrong += [NOTE | {"pinned": value} for value in (None, 1, "true")]
        wrong += [NOTE | {"id": id} for id in ("0", 12, "012")]
        wrong += [NOTE | {"links": one} for one in (None, "7", {}, [7], ["0"], ["7", None])]
        wrong += [NOTE | {"version": version} for version in (0, -1, "3")]
        wrong += [NOTE | {"record": id} for id in (None, "0", 7, "07", "orders/7")]
        wrong += [NOTE | {"cites": one} for one in (None, "a/1", [1], {})]
        bodies = [FOUND | {"notes": [NOTE, note]} for note in wrong]
        bodies += [{key: FOUND[key] for key in FOUND if key != name} for name in FOUND]
        bodies += [FOUND | {"notes": value} for value in (None, {}, [None], ["x"])]
        for body in bodies:
            server = self.false(answer(body))
            with self.subTest(body), kind(server.url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.recall("x"))

    @both
    def test_no_part_of_a_note_is_in_a_log(self, kind) -> None:
        texts = [name for name, value in (NOTE | MORE).items() if isinstance(value, str)]
        texts.remove("id")
        note = NOTE | dict.fromkeys(texts, MARKER)
        with kind(self.false(answer(FOUND | {"notes": [note]})).url, MARKER) as client:
            found = client.recall()
        self.assertEqual(found.notes[0].text, MARKER)
        self.assertNotIn(MARKER, repr(found) + str(found) + repr(found.notes))
        self.assertEqual(repr(found.notes[0]), "Note(id=12, version=3)")
        # ``fails`` looks for the marker in the error and in its variables.
        for wrong in (note | {"version": "x"}, note | {"id": MARKER}, note | {"by": [MARKER]}):
            server = self.false(answer(FOUND | {"notes": [note, wrong]}))
            with kind(server.url, MARKER) as client:
                self.fails(honkdb.ProtocolError, lambda c=client: c.recall())

    @both
    def test_it_is_a_read(self, kind) -> None:
        busy = refusal(503, "busy").replace(b"\r\n\r\n", b"\r\nRetry-After: 0\r\n\r\n", 1)
        server = self.false(lambda _, count: [busy, None, answer(FOUND)][count - 1])
        with kind(server.url, MARKER, write_keys=True) as client:
            self.assertEqual(client.recall().notes[0].id, 12)
        self.assertEqual(len(server.requests), 3)
        self.assertNotIn(b"Idempotency-Key", b"".join(server.requests))
        server = self.false(silence)
        with kind(server.url, MARKER, retries=0) as client:
            self.fails(honkdb.ConnectionFailed, client.recall)

    @both
    def test_a_blank_text_is_not_sent(self, kind) -> None:
        # All characters that the server removes at the ends of a text, and those of Python.
        spaces = [*range(0x9, 0xE), 0x20, 0x85, 0xA0, 0x1680, *range(0x2000, 0x200B)]
        spaces += [0x2028, 0x2029, 0x202F, 0x205F, 0x3000, *range(0x1C, 0x20)]
        blank = ["", "   ", "".join(map(chr, spaces)), *map(chr, spaces)]
        server = self.false(lambda one, _: answer(FOUND if b"/recall " in one else TRIED))
        with kind(server.url, MARKER) as client:
            for text in blank:
                for name in ("also", "about", "space", "source", "until"):
                    more: dict[str, Any] = {name: text}
                    for call in (
                        lambda x=more: client.remember("a", "b", **x),
                        lambda x=more: client.write([REMEMBER | x]),
                        lambda x=more: client.dry_run([REMEMBER | x]),
                    ):
                        error = self.fails(honkdb.ConfigError, call)
                        self.assertIn(f"{name} must not be None or blank", str(error))
                for name in ("text", "topic", "about", "space"):
                    error = self.fails(
                        honkdb.ConfigError, lambda n=name, x=text: client.recall(**{n: x})
                    )
                    self.assertIn(f"{name} must not be None or blank", str(error))
            self.assertEqual(server.requests, [])
            # The server keeps these characters, so each is a text. All others go out as given.
            for text in ("\ufeff", "\u200b", " a "):
                client.dry_run([REMEMBER | {"space": text}])
                client.recall(space=text)
                self.assertEqual(body_of(server.requests[-2])["changes"][0]["space"], text)
                self.assertEqual(body_of(server.requests[-1]), {"space": text})

    @both
    def test_a_lost_filter_is_not_sent(self, kind) -> None:
        server = self.false(silence)
        names = ("text", "topic", "about", "space", "pinned", "from_others", "limit", "max_bytes")
        names += ("vector", "record", "ids", "steps")
        with kind(server.url, MARKER) as client:
            for name in names:
                error = self.fails(
                    honkdb.ConfigError, lambda n=name: client.recall(**{n: None})
                )
                self.assertIn(f"{name} must not be None or blank", str(error))
            self.fails(honkdb.ConfigError, lambda: client.recall(None))
        self.assertEqual(server.requests, [])

    @both
    def test_the_limits_of_an_answer(self, kind) -> None:
        many = FOUND | {"notes": [NOTE] * 200}
        with kind(self.false(answer(many)).url, MARKER, max_values=1000) as client:
            error = self.fails(honkdb.ProtocolError, client.recall)
            self.assertEqual(error.code, "answer_too_large")

    @both
    def test_info(self, kind) -> None:
        for members, wanted in (({}, False), ({"memory": False}, False), ({"memory": True}, True)):
            with kind(self.false(answer({"version": "9"} | members)).url, MARKER) as client:
                found = client.info()
                self.assertIs(found.memory, wanted)
                self.assertEqual(found.other, {})
        with kind(self.false(answer({"version": "9", "memory": 1})).url, MARKER) as client:
            self.fails(honkdb.ProtocolError, client.info)


class Real(unittest.TestCase):
    def setUp(self) -> None:
        self.server = RealServer(content="demo")
        self.addCleanup(self.server.close)
        self.token = self.server.add_token("agent", "write")
        with honkdb.Client(self.server.url, self.server.token) as client:
            client.write([{"op": "create_memory"}])

    @both
    def test_a_note_and_its_versions(self, kind) -> None:
        with kind(self.server.url, self.token, write_keys=True) as client:
            self.assertIs(client.info().memory, True)
            first = client.remember(
                "Refund_rule",
                "14 days.",
                also="money back",
                about="customers",
                source="a call",
                until=datetime.date(2099, 1, 2),
                pinned=True,
            )
            self.assertEqual((first.version, first.changed), (1, True))
            note = client.recall("Do I get my money back?").notes[0]
            self.assertEqual((note.id, note.version, note.topic), (first.id, 1, "refund rule"))
            self.assertEqual((note.by, note.role, note.about), ("agent", "write", "customers"))
            self.assertEqual((note.pinned, note.source, note.links), (True, "a call", []))
            self.assertTrue(note.until and note.until.startswith("2099-01-02"))
            self.assertEqual(note.other, {})

            with self.assertRaises(honkdb.NoteExistsError):
                client.remember("refund rule", "30 days.", about="customers")
            second = client.remember("refund rule", "30 days.", about="customers", replaces=1)
            self.assertEqual((second.id, second.version), (first.id, 2))
            # The same note a second time changes nothing.
            again = client.remember("refund rule", "30 days.", about="customers", replaces=1)
            self.assertEqual((again.version, again.changed), (2, False))
            with self.assertRaises(honkdb.RecordChangedError):
                client.forget(note.id, 1)
            tried = client.dry_run([REMEMBER, {"op": "forget", "id": note.id, "version": 2}])
            assert tried.notes
            self.assertEqual((tried.notes[0].id, tried.notes[0].changed), (None, True))
            client.forget(note.id, 2)
            with self.assertRaises(honkdb.RequestError) as caught:
                client.forget(note.id, 2)
            self.assertEqual(caught.exception.code, "record_not_found")
            self.assertEqual(client.recall("refund").notes, [])

    @both
    def test_links_and_vectors(self, kind) -> None:
        with kind(self.server.url, self.token) as client:
            cats = client.remember("cats", "They sleep.", vector=Vector("m", [0.9, 0.1]))
            cars = client.remember("cars", "They drive.", vector=Vector("m", (0.1, 0.9)))
            assert cats.id and cars.id
            linked = client.remember("transfer", "It needs three days.", links=[cats.id])
            found = client.recall(vector=Vector("m", [1, 0])).notes
            # The linked note comes too.
            self.assertEqual(found[0].id, cats.id)
            self.assertIn(cars.id, [note.id for note in found])
            self.assertEqual(client.recall(vector=Vector("n", [1, 0])).notes, [])
            found = client.recall("transfer").notes
            self.assertEqual([note.id for note in found], [linked.id, cats.id])
            self.assertEqual([note.links for note in found], [[cats.id], []])
            for wrong in ([0, 0], [1.0] * 4097):
                with self.assertRaises(honkdb.RequestError) as caught:
                    client.recall(vector=Vector("m", wrong))
                self.assertEqual(caught.exception.code, "invalid_value")
            client.remember("large", "x", vector=Vector("m", [0.123456789] * 4096))
            with self.assertRaises(honkdb.RequestError) as caught:
                client.remember("a", "b", links=[999])
            self.assertEqual(caught.exception.code, "record_not_found")

    @both
    def test_notes_about_one_record(self, kind) -> None:
        with kind(self.server.url, self.token) as client:
            # In the demo, each order has a link to its customer.
            text = "orders | sort id | take 1 | select id, customer"
            [(order, customer)] = client.query(text).rows
            cites = [f"orders/{order}"]
            habit = client.remember(
                "habit", "Pays late.", about="customers", record=customer, cites=cites
            )
            general = client.remember("habit", "Most pay on time.", about="customers")
            assert habit.id and general.id and habit.id != general.id
            found = client.recall(about="orders", record=order, steps=True)
            note = found.notes[0]
            self.assertEqual((note.id, note.record, note.cites), (habit.id, customer, cites))
            start, linked, first = found.steps[:3]
            self.assertEqual((start.record, start.from_step), (cites[0], None))
            self.assertEqual((linked.record, linked.from_step), (f"customers/{customer}", 0))
            self.assertEqual((first.note, first.from_step), (habit.id, 1))
            one = client.recall(ids=[general.id, 999])
            self.assertEqual(([note.id for note in one.notes], one.steps), ([general.id], []))
            with self.assertRaises(honkdb.RequestError) as caught:
                client.recall(record=order)
            self.assertEqual(caught.exception.code, "invalid_value")
            with self.assertRaises(honkdb.RequestError) as caught:
                client.remember("a", "b", cites=["orders/999999"])
            self.assertEqual(caught.exception.code, "record_not_found")
            client.forget(habit.id, habit.version)
            client.forget(general.id, general.version)


if __name__ == "__main__":
    unittest.main()
