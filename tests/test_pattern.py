"""The question about a pattern, with false servers and with a real one."""

from __future__ import annotations

import copy
import json
import pickle
import traceback
import unittest
from typing import Any

import lobsterdb
from support import MARKER, Attack, RealServer, answer, both

PART = {"start": 0, "end": 6, "level": 0, "text": "a digit"}
EXAMPLE = {"id": "9007199254740993", "value": "x", "cut": True, "fits": False}
COLUMN = {"fits": 3, "breaks": 1, "empty": 2, "examples": [EXAMPLE], "condition": "a matches b"}
BODY: dict[str, Any] = {"parts": [PART], "values": []}
PLACE = {"collection": "orders", "field": "status"}


def without(source: dict[str, Any], name: str) -> dict[str, Any]:
    return {key: value for key, value in source.items() if key != name}


class Patterns(Attack):
    @both
    def test_the_requests_and_the_answer(self, kind) -> None:
        values = [{"fits": True}, {"fits": False, "stops_at": 0}, {"fits": False, "new": MARKER}]
        body = BODY | {"values": values, "column": COLUMN | {"new": 1}, "more": MARKER}

        def reply(request: bytes, _: int) -> bytes:
            return answer(body if b"column" in request else BODY)

        server = self.false(reply)
        with kind(server.url, MARKER) as client:
            short = client.try_pattern("a")
            long = client.try_pattern("a", ("b", "", "é"), **PLACE)
        sent = [json.loads(one.partition(b"\r\n\r\n")[2]) for one in server.requests]
        whole = {"pattern": "a", "values": ["b", "", "é"], "column": PLACE}
        self.assertEqual(sent, [{"pattern": "a", "values": []}, whole])
        self.assertTrue(all(one.startswith(b"POST /v1/pattern ") for one in server.requests))
        self.assertEqual((short.values, short.column, short.other), ([], None, {}))
        part = short.parts[0]
        self.assertEqual((part.start, part.end, part.level, part.text), (0, 6, 0, "a digit"))
        self.assertEqual(
            [(one.fits, one.stops_at) for one in long.values],
            [(True, None), (False, 0), (False, None)],
        )
        self.assertEqual(long.values[2].other, {"new": MARKER})
        column = long.column
        assert column
        self.assertEqual((column.fits, column.breaks, column.empty), (3, 1, 2))
        self.assertEqual((column.condition, column.other), ("a matches b", {"new": 1}))
        example = column.examples[0]
        self.assertEqual((example.id, example.value, example.cut), (9007199254740993, "x", True))
        self.assertEqual((example.fits, example.stops_at), (False, None))
        self.assertEqual(copy.deepcopy(long), long)
        self.assertEqual(pickle.loads(pickle.dumps(long)), long)

    @both
    def test_a_lost_value_is_not_sent(self, kind) -> None:
        server = self.false(answer(BODY))
        with kind(server.url, MARKER) as client:
            for pattern in (None, 1, b"a", ["a"], "\ud800"):
                self.fails(lobsterdb.ConfigError, lambda x=pattern: client.try_pattern(x))
            for values in (None, "abc", b"abc", 1, {"a": 1}, [None], [1], ["a", b"b"], ["\ud800"]):
                self.fails(lobsterdb.ConfigError, lambda x=values: client.try_pattern("a", x))
            wrong: list[dict[str, Any]] = [{"collection": "a"}, {"field": "a"}]
            for value in (None, "", " ", 1, ["a"]):
                wrong += [{"collection": value}, {"field": value}]
                wrong += [PLACE | {"collection": value}, PLACE | {"field": value}]
            for place in wrong:
                self.fails(
                    lobsterdb.ConfigError, lambda x=place: client.try_pattern("a", ["b"], **x)
                )
        self.assertEqual(server.requests, [])

    @both
    def test_a_wrong_answer(self, kind) -> None:
        fits = {"fits": True}
        good = {"parts": [PART], "values": [fits], "column": COLUMN}
        bodies: list[Any] = [without(good, name) for name in good]
        bodies += [good | {"values": one} for one in ([], [fits, fits], [fits | {"stops_at": 0}])]
        for stop in (-1, None, "1", 1.0):
            bodies.append(good | {"values": [{"fits": False, "stops_at": stop}]})
        for name in PART:
            bodies += [good | {"parts": [one]} for one in (without(PART, name), PART | {name: -1})]
        for name in COLUMN:
            columns = without(COLUMN, name), COLUMN | {name: -1}
            bodies += [good | {"column": one} for one in columns]
        for name in EXAMPLE:
            examples = without(EXAMPLE, name), EXAMPLE | {name: -1}
            bodies += [good | {"column": COLUMN | {"examples": [one]}} for one in examples]
        bodies += [good | {"column": None}]
        for body in bodies:
            with self.subTest(body), kind(self.false(answer(body)).url, MARKER) as client:
                self.fails(
                    lobsterdb.ProtocolError, lambda c=client: c.try_pattern("a", ["b"], **PLACE)
                )
        # Nobody asked for a field, so the answer is one to another question.
        with kind(self.false(answer(good)).url, MARKER) as client:
            self.fails(lobsterdb.ProtocolError, lambda: client.try_pattern("a", ["b"]))

    @both
    def test_no_value_is_in_a_log(self, kind) -> None:
        private = "PRIVATE-TEXT"
        example = EXAMPLE | {"value": private}
        column = COLUMN | {"condition": private, "examples": [example]}
        body = {"parts": [PART | {"text": private}], "values": [{"fits": True}], "column": column}
        with kind(self.false(answer(body)).url, MARKER) as client:
            found = client.try_pattern(private, [private], **PLACE)
        self.assertEqual(found.column and found.column.examples[0].value, private)
        for value in (found, found.parts, found.column, found.column.examples):
            self.assertNotIn(private, repr(value) + str(value))
        refusal = answer({"error": {"code": "invalid_query", "message": private}}, 400)
        for reply in (refusal, answer(body | {"values": [private]}), None):
            server = self.false(lambda *_, reply=reply: reply)
            with kind(server.url, MARKER, retries=0) as client:
                for more in ({}, {"collection": private}, dict.fromkeys(PLACE, private)):
                    try:
                        error: Any = client.try_pattern(private, [private], **more)
                    except lobsterdb.LobsterError as caught:
                        error = caught
                    self.assertIsInstance(error, lobsterdb.LobsterError)
                    shown = "".join(traceback.format_exception(error)) + repr(vars(error))
                    self.assertNotIn(private, shown)

    @both
    def test_a_real_server(self, kind) -> None:
        server = RealServer(content="demo")
        self.addCleanup(server.close)
        token = server.add_token("reader", "read")
        with kind(server.url, token) as client:
            tried = client.try_pattern("é[0-9]+", ["é1", "é", "é1x"])
            self.assertEqual(
                [(one.fits, one.stops_at) for one in tried.values],
                [(True, None), (False, None), (False, 3)],
            )
            count = len(client.query("customers", max_rows=9000).rows)
            column = client.try_pattern("x", collection="customers", field="name").column
            assert column
            self.assertEqual((column.fits, column.breaks + column.empty), (0, count))
            wanted = client.query("customers | take 1 | select id, name").rows[0]
            self.assertEqual([column.examples[0].id, column.examples[0].value], wanted)
            for pattern, code in (("a(b", "invalid_query"), ("(a{1000}){1000}", "invalid_input")):
                with self.assertRaises(lobsterdb.RequestError) as caught:
                    client.try_pattern(pattern)
                self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
