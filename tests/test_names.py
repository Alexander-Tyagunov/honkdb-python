"""Names in the objects of an answer: each one only once, and only in the exact form."""

from __future__ import annotations

import json
import os
import random
import unittest

import lobsterdb
from lobsterdb import ProtocolError
from lobsterdb._decode import read_json
from support import MARKER, WRITE, Attack, answer, both

ROUNDS = int(os.environ.get("LOBSTER_ROUNDS", "20000"))
SAVED = '"inserted_ids":["1"]'
STATS = '"stats":{"rows":1,"truncated":false}'
JSON = '{"a":1,"a":{"b":[{"c":1.5,"c":2.5}]}}'
LAST = {"a": {"b": [{"c": 2.5}]}}


def write(client):
    return client.write(WRITE)


def query(client):
    return client.query("things")


def dry_run(client):
    return client.dry_run(WRITE)


class Names(Attack):
    def ask(self, kind, text: str, call, status: int = 200):
        """Runs one operation with a server that sends this text."""
        server = self.false(answer(text.encode(), status))
        try:
            with kind(server.url, MARKER, retries=2) as client:
                return call(client)
        finally:
            self.assertEqual(len(server.requests), 1)

    def refuses(self, kind, text: str, call, status: int = 200) -> None:
        with self.subTest(text, status=status):
            error = self.fails(ProtocolError, lambda: self.ask(kind, text, call, status))
            self.assertEqual(error.code, "repeated_name")

    def leaves_open(self, kind, text: str, status: int = 200) -> str | None:
        """The outcome of a write is unknown. Returns the reason."""
        with self.subTest(text, status=status):
            return self.fails(
                lobsterdb.UnknownOutcomeError, lambda: self.ask(kind, text, write, status)
            ).detail

    @both
    def test_a_repeated_name_in_an_error_is_never_an_outcome(self, kind) -> None:
        repeats = (
            r'{"error":{"code":"in_progress","code":"not_unique","message":"x"}}',
            r'{"error":{"code":"in_progress","\u0063ode":"not_unique","message":"x"}}',
            r'{"error":{"code":"in_progress","message":"x"},'
            r'"error":{"code":"not_unique","message":"x"}}',
            r'{"error":{"code":"not_unique","message":"x","more":[{"a":1,"a":1}]}}',
            r'{"error":{"code":"not_unique","message":"x"},"é":1,"\u00e9":1}',
        )
        for text in repeats:
            for status in (400, 409, 503, 507):
                self.assertEqual(self.leaves_open(kind, text, status), "repeated_name")
                self.refuses(kind, text, query, status)
        good = '{"error":{"code":"not_unique","message":"code","more":[{"a":1},{"a":1}]}}'
        error = self.fails(lobsterdb.RequestError, lambda: self.ask(kind, good, write, 409))
        self.assertEqual(error.code, "not_unique")

    @both
    def test_a_repeated_name_also_counts_without_reuse(self, kind) -> None:
        text = '{"error":{"code":"in_progress","code":"not_unique","message":"x"}}'
        server = self.false(answer(text.encode(), 409))
        with kind(server.url, MARKER, reuse_connections=False) as client:
            self.fails(lobsterdb.UnknownOutcomeError, lambda: write(client))
            self.fails(ProtocolError, lambda: query(client))

    @both
    def test_a_repeated_name_in_an_answer_is_an_error(self, kind) -> None:
        entry = '{"collection":"a","id":"1","id":"2","record":{}}'
        for text in (
            f'{{"committed":false,"committed":true,{SAVED}}}',
            f'{{"committed":true,{SAVED},"types":{{}},"types":{{}}}}',
            f'{{"committed":true,{SAVED},"types":{{"a":{{"n":"int","n":"string"}}}}}}',
            f'{{"committed":true,{SAVED},"defaults":[{entry}]}}',
            f'{{"committed":true,{SAVED},"triggers":[{{"a":1,"a":2}}]}}',
            f'{{"committed":true,{SAVED},"new":{{"a":[[{{"b":1,"b":2}}]]}}}}',
        ):
            self.assertEqual(self.leaves_open(kind, text), "repeated_name")
        good = f'{{"committed":true,{SAVED},"new":{{"a":[{{"b":1}},{{"b":2}}]}}}}'
        self.assertEqual(self.ask(kind, good, write).inserted_ids, [1])

        file = '{"size":1,"size":2}'
        for text in (
            f'{{"columns":["a"],"types":["int"],"types":["string"],"rows":[["1"]],{STATS}}}',
            f'{{"columns":["a"],"columns":["b"],"types":["int"],"rows":[["1"]],{STATS}}}',
            f'{{"columns":["a"],"types":["int"],"rows":[["1"]],"rows":[["2"]],{STATS}}}',
            '{"columns":[],"types":[],"rows":[],'
            '"stats":{"rows":0,"truncated":true,"truncated":false}}',
            # Only the type json is free, and only in its own column.
            f'{{"columns":["a"],"types":["file"],"rows":[[{file}]],{STATS}}}',
            f'{{"columns":["a","b"],"types":["json","file"],"rows":[[1,{file}]],{STATS}}}',
            f'{{"columns":["a"],"types":["json"],"rows":[],"other":[[{file}]],{STATS}}}',
        ):
            self.refuses(kind, text, query)

    @both
    def test_a_name_in_another_case_is_an_unknown_one(self, kind) -> None:
        for text in (
            '{"error":{"code":"in_progress","Code":"not_unique","message":"x"}}',
            '{"error":{"Code":"not_unique","message":"x"}}',
            '{"Error":{"code":"not_unique","message":"x"}}',
        ):
            self.leaves_open(kind, text, 409)
        for start in ('"committed":false,"Committed":true', '"Committed":true'):
            self.leaves_open(kind, f'{{{start},"inserted_ids":[]}}')
        more = f'"Types":["string"],"Columns":["b"],"Rows":[],{STATS}'
        text = f'{{"columns":["a"],"types":["int"],"rows":[["1"]],{more}}}'
        got = self.ask(kind, text, query)
        self.assertEqual((got.columns, got.types, got.rows), (("a",), ("int",), [[1]]))

    @both
    def test_a_value_of_the_type_json_can_have_a_repeated_name(self, kind) -> None:
        text = f'{{"columns":["n","j"],"types":["int","json"],"rows":[["1",{JSON}]],{STATS}}}'
        self.assertEqual(self.ask(kind, text, query).rows, [[1, LAST]])

        types = '"types":{"a":{"j":"json","f":"file"},"b":{}}'
        for collection, name in (("a", "j"), ("a", "f"), ("b", "j"), ("c", "j")):
            after = f'"before":null,"after":{{"{name}":{JSON}}}'
            entry = f'{{"collection":"{collection}","id":"1",{after}}}'
            text = f'{{"committed":false,"dry_run":true,{types},"records":[{entry}],"more":0}}'
            if (collection, name) == ("a", "j"):
                self.assertEqual(self.ask(kind, text, dry_run).records[0]["after"], {"j": LAST})
            else:
                self.refuses(kind, text, dry_run)

        # The history of one record does not repeat the name of the collection.
        text = f'{{{types},"states":[{{"change":1,"record":{{"j":{JSON}}}}}],"more":0}}'
        page = self.ask(kind, text, lambda client: client.history(collection="a", id=1))
        self.assertEqual(page.entries[0]["record"], {"j": LAST})
        self.refuses(kind, text, lambda client: client.history(collection="b", id=1))


class Search(unittest.TestCase):
    def test_the_reader_finds_each_repeated_name(self) -> None:
        chance = random.Random(7)
        names = ["a", "b", "é", 'q"', "\\", "{", "__proto__"]
        count = 0

        def make(level: int) -> tuple[str, bool]:
            """Returns a text, and if an object in it has a repeated name."""
            kind = chance.randrange(3) if level else 0
            if kind == 0:
                return chance.choice(["1", '"a"', r'"{\"a\":1,"', "null", "[]", "{}"]), False
            values = [make(level - 1) for _ in range(chance.randrange(4))]
            is_repeated = any(one[1] for one in values)
            if kind == 1:
                return f"[{' ,'.join(one[0] for one in values)}]", is_repeated
            used = chance.choices(names, k=len(values))
            parts = []
            for name, (value, _) in zip(used, values, strict=True):
                escaped = f'"\\u{ord(name[0]):04x}{json.dumps(name[1:])[1:]}'
                parts.append(f"{chance.choice([json.dumps(name), escaped])} : {value}")
            return f"{{{', '.join(parts)}}}", is_repeated or len(set(used)) < len(used)

        for _ in range(ROUNDS):
            text, is_repeated = make(6)
            code = None
            try:
                self.assertEqual(read_json(text.encode(), 1_000_000), json.loads(text))
            except ProtocolError as error:
                code = error.code
            self.assertEqual(code, "repeated_name" if is_repeated else None, text)
            count += is_repeated
        self.assertGreater(count, ROUNDS // 10)


if __name__ == "__main__":
    unittest.main()
