"""The limits of a real server for a write, those of the client for an answer, and ``json``."""

from __future__ import annotations

import json
import unittest

import lobsterdb
from support import MARKER, WRITE, Attack, RealServer, answer, both, result

FIELDS = [
    {"name": "n", "type": "int"},
    {"name": "s", "type": "string"},
    {"name": "j", "type": "json"},
]
COLLECTION = {"op": "create_collection", "collection": "things", "fields": FIELDS}

INFO = answer({"name": "lobsterdb", "idempotency": {"seconds": 3600}})
RECORD = answer(result([["1", "1"]], "int", "int", columns=["id", "n"]))
MANY = b'{"x":[%s]}'
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
# With ``max_values=1000``. The second one has fewer commas than that.
LARGE = {
    "values for this client .limit 1,000.. .*fields or entries.*max_values": answer(
        MANY % b",".join([b"0"] * 1001)
    ),
    "lists and objects for this client .limit 250.. .*max_values": answer(
        MANY % b",".join([b"[]"] * 251)
    ),
    "bytes for this client .limit 17,825,792.. Ask for fewer rows, fields or entries$": HEAD
    + b"Content-Length: 17825793\r\n\r\n",
    "bytes for this client .limit 17,825,792.. Ask for fewer": HEAD
    + b"Transfer-Encoding: chunked\r\n\r\n1100001\r\n",
}


def insert(**record: object) -> dict[str, object]:
    return {"op": "insert", "collection": "things", "record": record}


class Limits(unittest.TestCase):
    def start(self, *options: str) -> RealServer:
        server = RealServer(*options)
        self.addCleanup(server.close)
        with lobsterdb.Client(server.url, server.token) as client:
            client.write([COLLECTION])
        return server

    def count(self, client: lobsterdb.Client, query: str) -> int:
        return client.query(f"things | {query} | agg count()").rows[0][0]

    @both
    def test_a_server_with_little_memory_takes_smaller_requests(self, kind) -> None:
        server = self.start("--memory", "256")
        for write_keys in (False, True):
            with (
                self.subTest(write_keys=write_keys),
                kind(server.url, server.token, write_keys=write_keys) as client,
            ):
                with self.assertRaises(lobsterdb.RequestError) as caught:
                    client.write([insert(s="x" * (2 << 20))])
                self.assertEqual(caught.exception.code, "request_too_large")
                self.assertEqual(self.count(client, "where id > 0"), 0)
                # The connection or a new one works for the next call.
                [id] = client.write([insert(s="x" * (1 << 19))]).inserted_ids
                client.write([{"op": "delete", "collection": "things", "id": id}])

    @both
    def test_a_write_with_too_much_work_saves_nothing(self, kind) -> None:
        server = self.start()
        for write_keys in (False, True):
            with (
                self.subTest(write_keys=write_keys),
                kind(server.url, server.token, write_keys=write_keys) as client,
            ):
                [id] = client.write([insert(n=0, s="x" * (1 << 20))]).inserted_ids
                # Each change reads and writes the large record.
                changes = [
                    {"op": "update", "collection": "things", "id": id, "record": {"n": n}}
                    for n in range(1, 201)
                ]
                with self.assertRaises(lobsterdb.RequestError) as caught:
                    client.write(changes)
                self.assertEqual(caught.exception.code, "write_too_large")
                self.assertEqual(self.count(client, f"where id = {id} and n = 0"), 1)
                client.write(changes[:2])
                self.assertEqual(self.count(client, f"where id = {id} and n = 2"), 1)

    @both
    def test_a_deep_value_comes_back_in_each_answer(self, kind) -> None:
        server = self.start()
        # The deepest value that the server has. Over HTTP, only a fixed text in a rule can be so.
        text = "[" * 127 + "]" * 127
        rule = f'on insert do insert things {{ n: 1, j: "{text}" }}'
        with kind(server.url, server.token) as client:
            source = {"op": "create_collection", "collection": "source", "fields": FIELDS[:1]}
            triggers = [{"name": "deep", "rule": rule}]
            client.write([{"op": "keep_history", "days": 30}, source])
            client.write([{"op": "set_triggers", "collection": "source", "triggers": triggers}])
            saved = client.write([{"op": "insert", "collection": "source", "record": {"n": 1}}])
            value = json.loads(text)
            self.assertEqual(client.query("things | select j").rows, [[value]])
            delete = {"op": "delete", "collection": "things", "id": 1}
            self.assertEqual(client.dry_run([delete]).records[0]["before"]["j"], value)
            [entry] = client.history(collection="things", id=1).entries
            self.assertEqual(entry["after"]["j"], value)
            entries = client.history(change=saved.change).entries
            self.assertIn(value, [one["after"].get("j") for one in entries])
            client.edit("things", 1, ["n"], lambda _: {"n": 2})
            self.assertEqual(self.count(client, "where n = 2"), 1)

    @both
    def test_a_whole_number_in_json_keeps_all_digits(self, kind) -> None:
        server = self.start()
        value = {"n": [2**64 + 1, -(10**40) - 1, 0.1, 1.5e300, "1.0"]}
        with kind(server.url, server.token) as client:
            [id] = client.write([insert(j=value)]).inserted_ids
            [[got]] = client.query(f"things | where id = {id} | select j").rows
            self.assertEqual(got, value)
            self.assertEqual([type(one) for one in got["n"]], [int, int, float, float, str])
            # It is above the largest float.
            with self.assertRaises(lobsterdb.RequestError) as caught:
                client.write([insert(j=10**400)])
            self.assertEqual(caught.exception.code, "invalid_request")


class Large(Attack):
    @both
    def test_a_read_with_a_too_large_answer(self, kind) -> None:
        for text, sent in LARGE.items():
            server = self.false(sent)
            with self.subTest(text), kind(server.url, MARKER, max_values=1000) as client:
                calls = [
                    lambda c=client: c.query("things"),
                    lambda c=client: c.history(),
                    lambda c=client: c.edit("things", 1, ["n"], lambda _: {"n": 2}),
                ]
                for call in calls:
                    error = self.fails(lobsterdb.ProtocolError, call)
                    self.assertEqual(error.code, "answer_too_large")
                    self.assertRegex(str(error), text)
                self.assertEqual(len(server.requests), len(calls))

    @both
    def test_a_write_with_a_too_large_answer_goes_out_once(self, kind) -> None:
        for text, sent in LARGE.items():

            def reply(request: bytes, _: int, sent: bytes = sent) -> bytes:
                if request.startswith(b"GET /v1/info "):
                    return INFO
                return RECORD if request.startswith(b"POST /v1/query ") else sent

            for write_keys in (False, True):
                server = self.false(reply)
                more = {"max_values": 1000, "write_keys": write_keys}
                with self.subTest(text, **more), kind(server.url, MARKER, **more) as client:
                    calls = [
                        lambda c=client: c.write(WRITE),
                        lambda c=client: c.edit("things", 1, ["n"], lambda _: {"n": 2}),
                    ]
                    for call in calls:
                        error = self.fails(lobsterdb.UnknownOutcomeError, call)
                        shown = (error.code, error.reason)
                        self.assertEqual(shown, ("unknown_outcome", "answer_too_large"))
                    writes = [one for one in server.requests if one.startswith(b"POST /v1/write ")]
                    self.assertEqual(len(writes), len(calls))

    @both
    def test_a_too_large_file(self, kind) -> None:
        server = self.false(HEAD + b"Content-Length: 26214401\r\n\r\n")
        with kind(server.url, MARKER) as client:
            error = self.fails(lobsterdb.ProtocolError, lambda: client.download_file("a", 1, "f"))
            self.assertEqual(error.code, "answer_too_large")
            self.assertRegex(str(error), "bytes for this client .limit 26,214,400.$")

    @both
    def test_an_answer_can_have_131_levels(self, kind) -> None:
        # Three levels are around the value.
        lists = "[" * 128 + "]" * 128
        objects = '{"a":' * 127 + '{"b":1,"b":2}' + "}" * 127
        mixed = '[{"a":' * 64 + "1" + "}]" * 64
        for text in (lists, objects, mixed):
            body = json.dumps(result([["VALUE"]], "json")).replace('"VALUE"', "%s")
            replies = {128: body % text, 129: body % f"[{text}]"}
            for depth, sent in replies.items():
                server = self.false(answer(sent.encode()))
                with self.subTest(text[:9], depth=depth), kind(server.url, MARKER) as client:
                    if depth == 128:
                        self.assertEqual(client.query("things").rows, [[json.loads(text)]])
                        continue
                    error = self.fails(lobsterdb.ProtocolError, lambda c=client: c.query("things"))
                    self.assertEqual(error.code, "invalid_answer")
                    self.assertIn("more than 131 levels", str(error))

    @both
    def test_the_limit_of_the_server_keeps_its_code(self, kind) -> None:
        refused = answer({"error": {"code": "result_too_large", "message": "x"}}, 422)
        with kind(self.false(refused).url, MARKER) as client:
            error = self.fails(lobsterdb.RequestError, lambda: client.query("things"))
            self.assertEqual((error.code, error.status), ("result_too_large", 422))


if __name__ == "__main__":
    unittest.main()
