"""Answers with a wrong type in each place.

A caller gets a value or an error of this package. After a write that was sent, an error always says
that the data is perhaps saved.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

import honkdb
from honkdb import _decode
from support import MARKER, WRITE, Attack, answer, both

WRONG = [None, 7, 1.5, "x", True, [], {}, [None], [[]], [{}], ["x"], {"x": None}, {"x": {}}]
RECORD = {"collection": "orders", "id": "1", "record": {"n": "5", "j": {"a": [1]}}}
STATE = {"collection": "orders", "id": "1", "before": {"n": "5"}, "after": "purged"}
TYPES = {"orders": {"n": "int", "j": "json"}}
BODIES: dict[str, Any] = {
    "query": {
        "columns": ["a", "b"],
        "types": ["int", "money EUR"],
        "rows": [["1", "2.50"]],
        "stats": {"rows": 1, "truncated": False, "plan": "x", "scanned": 1, "elapsed_us": 1},
    },
    "write": {
        "committed": True,
        "inserted_ids": ["1"],
        "change": 1,
        "types": TYPES,
        "defaults": [RECORD],
        "defaults_complete": True,
        "triggers": [{"name": "x"}],
    },
    "dry_run": {
        "dry_run": True,
        "committed": False,
        "types": TYPES,
        "records": [STATE],
        "more": 0,
        "triggers": [{}],
    },
    "history": {"types": TYPES, "states": [STATE], "more": 0},
    "history of a record": {
        "types": TYPES,
        "changes": [{"change": 1, "before": {"n": "5"}, "after": None}],
        "more": 0,
    },
    "upload_file": {"committed": True, "change": 1},
    "backup": {"file": "x", "records": 1},
    "remember": {
        "committed": True,
        "inserted_ids": [],
        "notes": [{"id": "1", "version": 1, "changed": True}],
    },
    "forget": {"committed": True, "inserted_ids": []},
    "recall": {
        "notes": [
            {
                "id": "1",
                "topic": "a",
                "text": "b",
                "by": "c",
                "role": "read",
                "version": 1,
                "created": "x",
                "updated": "x",
                "about": "x",
                "pinned": True,
                "record": "3",
                "cites": ["x/1"],
            }
        ],
        "more": 0,
        "from_others": 0,
        "steps": [
            {"record": "x/1", "by": "start"},
            {"note": "1", "by": "about", "from": 0, "score": 0.5},
        ],
    },
    "content": {
        "pages": [{"document": 1, "blocks": [{"id": 1, "settings": {"a": [1.5]}}]}],
        "next": {"after": "x"},
    },
    "try_pattern": {
        "parts": [{"start": 0, "end": 1, "level": 0, "text": "x"}],
        "values": [{"fits": False, "stops_at": 0}],
        "column": {
            "fits": 1,
            "breaks": 1,
            "empty": 0,
            "examples": [{"id": "1", "value": "x", "cut": True, "fits": False, "stops_at": 0}],
            "condition": "x",
        },
    },
    "schema": {
        "version": "x",
        "zone": "x",
        "history": {"days": 1},
        "caller": {"name": "x", "role": "x", "database_role": "x", "can_remember": True},
        "collections": [
            {
                "name": "x",
                "access": "x",
                "memory": True,
                "is_filtered": False,
                "count": 1,
                "fields": [
                    {
                        "name": "x",
                        "type": "x",
                        "indexed": True,
                        "required": True,
                        "unique": True,
                        "choices": ["x"],
                        "default": "x",
                        "default_expression": "x",
                        "auto": "x",
                    }
                ],
                "computed": [{"name": "x", "type": "x", "expression": "x"}],
                "checks": [{"condition": "x", "message": "x"}],
                "unique_together": [["x", "y"]],
            }
        ],
    },
    "load": {
        "committed": True,
        "change": 1,
        "inserted": 1,
        "updated": 0,
        "deleted": 0,
        "refs": {"t1": "1"},
    },
    "dry_run_load": {
        "committed": False,
        "dry_run": True,
        "inserted": 1,
        "updated": 0,
        "deleted": 0,
        "roles_changed": ["x"],
    },
}
INSERT = [{"op": "insert", "collection": "orders", "ref": "t1", "record": {}}]
ERROR = {
    "error": {"code": "busy", "message": "x", "hint": "x", "position": 1, "start": 0, "end": 1}
}
CALLS: dict[str, Any] = {
    "query": lambda c: c.query("orders"),
    "write": lambda c: c.write(WRITE),
    "dry_run": lambda c: c.dry_run(WRITE),
    "history": lambda c: c.history(change=1),
    "history of a record": lambda c: c.history(collection="orders", id=1),
    "upload_file": lambda c: c.upload_file("orders", 1, "f", name="x", content=b"x"),
    "backup": lambda c: c.backup(),
    "remember": lambda c: c.remember("a", "b"),
    "forget": lambda c: c.forget(1, 1),
    "recall": lambda c: c.recall(),
    "content": lambda c: c.content("pages"),
    "try_pattern": lambda c: c.try_pattern("a", ["b"], collection="c", field="d"),
    "schema": lambda c: c.schema(),
    "load": lambda c: c.load(INSERT),
    "dry_run_load": lambda c: c.dry_run_load(INSERT),
}
WRITES = {"write", "load", "upload_file", "backup", "remember", "forget"}


def is_open(name: str, body: Any) -> bool:
    """Is it unknown after this wrong answer if the server saved something?"""
    if name in ("dry_run", "dry_run_load") and isinstance(body, dict):
        return body.get("dry_run") is not True or body.get("committed") is not False
    return name in WRITES


def changed(value: Any) -> Iterator[Any]:
    """Gives the value with each wrong value in each place, and without each member."""
    yield from WRONG
    if not isinstance(value, dict | list):
        return
    for name in value if isinstance(value, dict) else range(len(value)):
        copy = value.copy()
        for part in changed(value[name]):
            copy[name] = part
            yield copy
        del copy[name]
        yield copy


class Types(Attack):
    @both
    def test_a_wrong_type_in_an_answer_is_never_an_error_of_python(self, kind) -> None:
        data = b""
        server = self.false(lambda *_: data)
        count = 0
        with kind(server.url, MARKER, retries=0) as client:
            for name, call in CALLS.items():
                jobs = [(200, json.dumps(body)) for body in changed(BODIES[name])]
                for status in (400, 503):
                    jobs += [(status, json.dumps(body)) for body in changed(ERROR)]
                for status, text in jobs:
                    data = answer(text.encode(), status)
                    count += 1
                    shown = f"{name} {status} {text}"
                    try:
                        repr(call(client))
                        self.assertEqual(status, 200, shown)
                    except honkdb.HonkError as error:
                        # The guard in ``Call`` is only for faults that nobody knows.
                        self.assertNotIn("not readable", f"{error} {error.detail}", shown)
                        is_unknown = isinstance(error, honkdb.UnknownOutcomeError)
                        if status == 200:
                            self.assertEqual(is_unknown, is_open(name, json.loads(text)), shown)
        self.assertGreater(count, 1000)

    @both
    def test_an_unknown_fault_after_a_write_leaves_its_outcome_open(self, kind) -> None:
        server = self.false(answer(BODIES["write"]))
        faults = [TypeError, KeyError, AttributeError, UnicodeError, RecursionError, MemoryError]
        for fault in faults:
            with (
                self.subTest(fault.__name__),
                mock.patch.object(_decode, "_object", side_effect=fault("PRIVATE")),
                kind(server.url, MARKER) as client,
            ):
                error = self.fails(honkdb.UnknownOutcomeError, lambda c=client: c.write(WRITE))
                self.assertNotIn("PRIVATE", f"{error!r} {error}")
                self.fails(honkdb.ProtocolError, lambda c=client: c.query("orders"))
        self.assertEqual(len(server.requests), 2 * len(faults))


if __name__ == "__main__":
    unittest.main()
