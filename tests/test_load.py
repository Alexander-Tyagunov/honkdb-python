"""A load: its lines, its answer, and what the client refuses before it sends."""

from __future__ import annotations

import json
import re
import unittest

import lobsterdb
from lobsterdb import Ref, _requests
from support import MARKER, Attack, RealServer, answer, both

INSERT = {"op": "insert", "collection": "people", "ref": "t1", "record": {"name": "Ada"}}
LINKED = {"op": "insert", "collection": "people", "ref": "t2", "record": {"boss": Ref("t1")}}
UPDATE = {"op": "update", "collection": "people", "id": 7, "record": {"boss": Ref("t2")}}
DELETE = {"op": "delete", "collection": "people", "id": 8}
CHANGES = [INSERT, LINKED, UPDATE, DELETE]
CREATE = {"collection": "people", "fields": [{"name": "name", "type": "string"}]}
COUNTS = {"inserted": 2, "updated": 1, "deleted": 1}
SAVED = {"committed": True, "change": 41, **COUNTS, "refs": {"t1": "981", "t2": "982"}}
TRIED = {"committed": False, "dry_run": True, **COUNTS}
REPLAYED = "Lobster-Replayed: yes"
INFO = {"version": "0.2.0", "idempotency": {"seconds": 3600}}


def body_of(request: bytes) -> bytes:
    return request.partition(b"\r\n\r\n")[2]


class Load(Attack):
    def client(self, kind, *answers, **options):
        server = self.false(lambda _, count: answers[min(count, len(answers)) - 1])
        client = kind(server.url, MARKER, **options)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client, server

    @both
    def test_the_bytes(self, kind) -> None:
        client, server = self.client(kind, answer(SAVED), answer(TRIED), answer(TRIED))
        text = "a\nb\r\u2028é\\n"
        changes = [INSERT | {"record": {"name": text}}, *CHANGES[1:]]
        client.load(changes, create=CREATE, reason="May\n{}")
        client.dry_run_load(CHANGES, create=CREATE)
        client.dry_run_load(CHANGES)
        first, second, third = server.requests
        self.assertTrue(first.startswith(b"POST /v1/load HTTP/1.1\r\n"))
        self.assertIn(b"\r\nContent-Type: application/x-ndjson\r\n", first)
        self.assertNotIn(b"Idempotency-Key", first)
        body = body_of(first)
        self.assertTrue(body.endswith(b"}\n"))
        # The server divides the body only at a line feed.
        head, *lines = [json.loads(line) for line in body[:-1].split(b"\n")]
        self.assertEqual(head, {"reason": "May\n{}", "create": CREATE})
        self.assertEqual(lines[0]["record"], {"name": text})
        self.assertEqual(lines[1]["record"], {"boss": {"ref": "t1"}})
        self.assertEqual(lines[2]["record"], {"boss": {"ref": "t2"}})
        self.assertEqual(len(lines), 4)
        self.assertEqual(
            json.loads(body_of(second).split(b"\n")[0]), {"dry_run": True, "create": CREATE}
        )
        self.assertEqual(body_of(third).split(b"\n")[0], b'{"dry_run":true}')

    @both
    def test_the_result(self, kind) -> None:
        client, _ = self.client(kind, answer(SAVED | {"later": 1}))
        result = client.load(CHANGES)
        self.assertEqual((result.inserted, result.updated, result.deleted), (2, 1, 1))
        self.assertEqual((result.change, result.replayed), (41, False))
        self.assertEqual(result.refs, {"t1": 981, "t2": 982})
        self.assertEqual(result.other, {"later": 1})
        self.assertNotIn("t1", repr(result))
        client, _ = self.client(kind, answer(TRIED | {"roles_changed": ["own"]}), answer(TRIED))
        tried = client.dry_run_load(CHANGES)
        self.assertEqual((tried.inserted, tried.updated, tried.deleted), (2, 1, 1))
        self.assertEqual(tried.roles_changed, ["own"])
        self.assertIsNone(client.dry_run_load(CHANGES).roles_changed)

    @both
    def test_the_labels(self, kind) -> None:
        without = {name: value for name, value in SAVED.items() if name != "refs"}
        plain = [{name: v for name, v in one.items() if name != "ref"} for one in CHANGES[:2]]
        only = without | {"updated": 0, "deleted": 0}
        for body, changes, wanted in (
            (SAVED | {"refs": {"t1": "981"}}, CHANGES, {"t1": 981}),
            (SAVED | {"refs": {}}, CHANGES, {}),
            (without, CHANGES, None),
            (without | {"refs_complete": False}, CHANGES, None),
            (only, plain, {}),
        ):
            client, _ = self.client(kind, answer(body))
            self.assertEqual(client.load(changes).refs, wanted)
        for refs in ({"t3": "1"}, {"t1": "0"}, {"t1": 981}, {"t1": "x"}, ["981"], None):
            client, server = self.client(kind, answer(SAVED | {"refs": refs}))
            error = self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.load(CHANGES))
            self.assertEqual(error.reason, "invalid_answer")
            self.assertEqual(len(server.requests), 1)

    @both
    def test_a_wrong_answer(self, kind) -> None:
        wrong = [SAVED | {name: 3} for name in COUNTS]
        wrong += [{n: v for n, v in SAVED.items() if n != name} for name in COUNTS]
        wrong += [SAVED | {"committed": False}, SAVED | {"committed": 1}, TRIED, {}]
        wrong += [SAVED | {"change": "41"}, SAVED | {"inserted": True}]
        for body in wrong:
            client, server = self.client(kind, answer(body))
            self.fails(lobsterdb.UnknownOutcomeError, lambda c=client: c.load(CHANGES))
            self.assertEqual(len(server.requests), 1)
        for body in (TRIED | {"inserted": 1}, TRIED | {"deleted": None}):
            client, _ = self.client(kind, answer(body))
            self.fails(lobsterdb.ProtocolError, lambda c=client: c.dry_run_load(CHANGES))
        # A server that does not know the member would have saved the load.
        for body in (SAVED, TRIED | {"committed": True}, TRIED | {"dry_run": False}, {}):
            client, _ = self.client(kind, answer(body))
            error = self.fails(
                lobsterdb.UnknownOutcomeError, lambda c=client: c.dry_run_load(CHANGES)
            )
            self.assertEqual(error.reason, "invalid_answer")

    @both
    def test_a_lost_answer(self, kind) -> None:
        client, server = self.client(kind, None)
        self.fails(lobsterdb.UnknownOutcomeError, lambda: client.load(CHANGES))
        self.assertEqual(len(server.requests), 1)
        self.fails(lobsterdb.ConnectionFailed, lambda: client.dry_run_load(CHANGES))
        self.assertEqual(len(server.requests), 2)

    @both
    def test_a_lost_answer_with_a_key(self, kind) -> None:
        again = answer(SAVED | {"refs_complete": False}, 200, REPLAYED)
        client, server = self.client(
            kind, answer(INFO), None, answer(INFO), again, write_keys=True
        )
        result = client.load(CHANGES)
        self.assertTrue(result.replayed)
        self.assertIsNone(result.refs)
        loads = [one for one in server.requests if one.startswith(b"POST /v1/load")]
        self.assertEqual(len(loads), 2)
        first, second = [re.findall(rb"Idempotency-Key: (\S+)", one) for one in loads]
        self.assertEqual((first, len(first)), (second, 1))
        self.assertEqual(body_of(loads[0]), body_of(loads[1]))

    @both
    def test_an_error_has_the_line(self, kind) -> None:
        secret = "Ada"
        body = {"error": {"code": "not_unique", "message": secret, "position": 3}}
        client, _ = self.client(kind, answer(body, 409))
        error = self.fails(lobsterdb.RequestError, lambda: client.load(CHANGES))
        self.assertEqual((error.code, error.server_message().position), ("not_unique", 3))
        self.assertNotIn(secret, str(error) + repr(error))

    @both
    def test_refused_before_sending(self, kind) -> None:
        client, server = self.client(kind, answer(SAVED))
        for create in (None, {}, [], "people", CREATE | {"reuse_names": []}):
            for call in (client.load, client.dry_run_load):
                error = self.fails(
                    lobsterdb.ConfigError, lambda c=call, m=create: c(CHANGES, create=m)
                )
                self.assertIn("create", str(error))
        for ref in (None, "", " ", 1):
            for call in (client.load, client.dry_run_load, client.write):
                error = self.fails(
                    lobsterdb.ConfigError, lambda c=call, r=ref: c([INSERT | {"ref": r}])
                )
                self.assertIn("in change 1, ref", str(error))
        for change in (
            DELETE | {"id": "08"},
            UPDATE | {"expected": {}},
            INSERT | {"record": {"x": object()}},
            INSERT | {"record": {"x": float("nan")}},
        ):
            self.fails(lobsterdb.ConfigError, lambda c=change: client.load([c]))
        self.fails(lobsterdb.ConfigError, lambda: client.load(INSERT))
        self.assertEqual(server.requests, [])

    def test_a_wrong_label(self) -> None:
        for label in (None, "", 1):
            with self.assertRaises(lobsterdb.ConfigError):
                Ref(label)
        self.assertNotIn("t1", repr(Ref("t1")))

    @both
    def test_too_large(self, kind) -> None:
        client, server = self.client(kind, answer(SAVED))
        long = INSERT | {"record": {"name": "a" * (4 << 20)}}
        error = self.fails(lobsterdb.ConfigError, lambda: client.load([DELETE, long]))
        self.assertEqual(error.code, "too_large")
        self.assertIn("line 3", str(error))
        most, _requests.MAX_LOAD = _requests.MAX_LOAD, 1000
        try:
            size = len(b'{}\n{"op":"insert","collection":"p","record":{"t":""}}\n')
            for more in (0, 1):
                text = "a" * (1000 - size + more)
                change = {"op": "insert", "collection": "p", "record": {"t": text}}
                if more:
                    error = self.fails(lobsterdb.ConfigError, lambda c=change: client.load([c]))
                    self.assertEqual(error.code, "too_large")
                else:
                    self.fails(lobsterdb.UnknownOutcomeError, lambda c=change: client.load([c]))
        finally:
            _requests.MAX_LOAD = most
        self.assertEqual([len(body_of(one)) for one in server.requests], [1000])

    @both
    def test_the_limits_of_the_server(self, kind) -> None:
        info = INFO | {"limits": {"request_bytes": 4194304, "load_bytes": 14680064}}
        client, _ = self.client(kind, answer(info), answer(INFO))
        found = client.info()
        self.assertEqual((found.request_bytes, found.load_bytes), (4194304, 14680064))
        found = client.info()
        self.assertEqual((found.request_bytes, found.load_bytes), (None, None))


class RealLoad(unittest.TestCase):
    @both
    def test_with_a_real_server(self, kind) -> None:
        server = RealServer()
        self.addCleanup(server.close)
        boss = {"name": "boss", "type": "link people"}
        create = CREATE | {"fields": [{"name": "name", "type": "string"}, boss]}
        people = [INSERT, LINKED | {"record": {"name": "Bo", "boss": Ref("t1")}}]
        with kind(server.url, server.token, write_keys=True) as client:
            self.assertEqual(client.dry_run_load(people, create=create).inserted, 2)
            with self.assertRaises(lobsterdb.RequestError):
                client.query("people")
            result = client.load(people, create=create, reason="import")
            self.assertEqual(result.refs.keys(), {"t1", "t2"})
            rows = client.query("people | sort id | select id, name, boss.name").rows
            ids = [result.refs["t1"], result.refs["t2"]]
            self.assertEqual(rows, [[ids[0], "Ada", None], [ids[1], "Bo", "Ada"]])
            wrong = [INSERT, DELETE | {"id": 999_999}]
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.load(wrong)
            self.assertEqual(caught.exception.server_message().position, 3)
            self.assertEqual(client.query("people | agg count()").rows, [[2]])

    @both
    def test_an_error_before_the_server_has_all_lines(self, kind) -> None:
        """The server stops at the first wrong line, and the client still gets this error."""
        server = RealServer()
        self.addCleanup(server.close)
        text = "a" * 100_000
        changes = [{"op": "insert", "collection": "nothing", "record": {"t": text}}] * 80
        with kind(server.url, server.token) as client:
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.load([{"op": "create_index"}, *changes])
            self.assertEqual(caught.exception.server_message().position, 2)
            self.assertEqual(client.info().load_bytes, client.info().other["limits"]["load_bytes"])


if __name__ == "__main__":
    unittest.main()
