"""The client reads each value of the caller one time, and sends the value that it checked.

The values here change after the first time.
"""

from __future__ import annotations

import datetime
import json
import os
import unittest
from collections.abc import Mapping, Sequence
from decimal import Decimal

import lobsterdb
from support import MARKER, OK, Attack, answer, both, result

OTHER = "other\r\nX: 1"
SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})


class Text(str):
    """A text whose methods give another text than its content."""

    def _other(self, *_: object) -> str:
        return OTHER

    __str__ = __repr__ = __format__ = strip = _other

    def encode(self, *_: object) -> bytes:
        return OTHER.encode()


class Number(int):
    def __str__(self) -> str:
        return OTHER

    __repr__ = __str__

    def __format__(self, _: str) -> str:
        return OTHER


class Real(float):
    def __repr__(self) -> str:
        return OTHER


class Changing(dict):
    """Gives its values one time, and then others."""

    reads = 0

    def _value(self, name: object) -> object:
        self.reads += 1
        return super().__getitem__(name) if self.reads <= len(self) else OTHER

    def get(self, name: object, default: object = None) -> object:
        return self._value(name) if name in self else default

    __getitem__ = _value

    def items(self) -> list[tuple[object, object]]:
        return [(name, self._value(name)) for name in self]


class Names(Sequence):
    """A list that gives another name each time."""

    def __init__(self, *names: str) -> None:
        self.names, self.reads = names, 0

    def __len__(self) -> int:
        return len(self.names)

    def __getitem__(self, at: int) -> str:
        self.reads += 1
        name = self.names[at]
        return name if self.reads <= len(self.names) else OTHER


class Params(Mapping):
    reads = 0

    def __iter__(self):
        self.reads += 1
        return iter(["a"] if self.reads == 1 else [OTHER])

    def __getitem__(self, name: str) -> object:
        return 1

    def __len__(self) -> int:
        return 1


class Pair:
    """Gives another name the second time."""

    reads = 0

    def __iter__(self):
        self.reads += 1
        return iter(("n", 1) if self.reads == 1 else (1, OTHER))


class Pairs(dict):
    def items(self) -> list[Pair]:
        return [Pair()]


class Exact(Decimal):
    def is_finite(self) -> bool:
        return True

    def __format__(self, _: str) -> str:
        return OTHER

    __str__ = __repr__ = lambda self: OTHER


class Moment(datetime.datetime):
    """Has its own text one time, and then another one."""

    reads = 0

    def isoformat(self, *_: object) -> str:
        self.reads += 1
        return super().isoformat() if self.reads == 1 else OTHER

    def utcoffset(self) -> datetime.timedelta:
        return datetime.timedelta(0)

    def astimezone(self, *_: object) -> Moment:
        return self

    replace = astimezone


class Day(datetime.date):
    reads = 0

    def isoformat(self) -> str:
        self.reads += 1
        return super().isoformat() if self.reads == 1 else OTHER


class Zone(datetime.tzinfo):
    """Has an offset only the first time."""

    reads = 0

    def utcoffset(self, _: object) -> datetime.timedelta | None:
        self.reads += 1
        return datetime.timedelta(hours=1) if self.reads == 1 else None


class Path(os.PathLike):
    reads = 0

    def __fspath__(self) -> str:
        self.reads += 1
        return "/does/not/exist/x"


def body_of(request: bytes) -> dict:
    return json.loads(request.partition(b"\r\n\r\n")[2])


class Once(Attack):
    @both
    def test_a_change_is_the_checked_one(self, kind) -> None:
        server = self.false(SAVED)
        changes = [
            Changing(op="update", collection=Text("a"), id=7, record=Changing(n=Number(1))),
            Changing(op="delete", collection="a", id=Number(7), expected=Changing(n=Real(1.5))),
            Changing(op="insert", collection="a", record=Changing({"id": "7", Text("t"): "x"})),
        ]
        wanted = [
            {"op": "update", "collection": "a", "id": 7, "record": {"n": 1}},
            {"op": "delete", "collection": "a", "id": 7, "expected": {"n": 1.5}},
            {"op": "insert", "collection": "a", "record": {"id": "7", "t": "x"}},
        ]
        with kind(server.url, MARKER) as client:
            client.write(changes, reason=Text("why"))
            for id in (OTHER, "01", -1, Number(-1), Text("01"), 1.5):
                change = Changing(op="delete", collection="a", id=id)
                self.fails(lobsterdb.ConfigError, lambda c=change: client.write([c]))
        self.assertEqual(len(server.requests), 1)
        self.assertEqual(body_of(server.requests[0]), {"changes": wanted, "reason": "why"})

    @both
    def test_expected_without_a_field_is_refused(self, kind) -> None:
        server = self.false(SAVED)
        delete = {"op": "delete", "collection": "a", "id": 7}
        update = {"op": "update", "collection": "a", "id": 7, "record": {"n": 1}}
        wrong = (None, {}, [], [{"n": 1}], (), "", "n", 0, 1, False, True, Changing())
        with kind(server.url, MARKER) as client:
            for value in wrong:
                for change in (delete, update):
                    bad = change | {"expected": value}
                    for changes, position in (([bad], 1), ([update, delete, bad], 3)):
                        for call in (client.write, client.dry_run):
                            error = self.fails(
                                lobsterdb.ConfigError, lambda f=call, c=changes: f(c)
                            )
                            self.assertIn(f"expected in change {position} must", str(error))
            self.assertEqual((server.requests, server.received), ([], b""))
            # Only a name inside of it can have no value. It means that the field is empty.
            good = [delete, update, delete | {"expected": {"n": None}}]
            client.write(good)
        self.assertEqual(body_of(server.requests[0]), {"changes": good})

    @both
    def test_expected_is_checked_in_the_copy(self, kind) -> None:
        class Late(dict):
            """It has a field at the first look, and none later, or the other way round."""

            def __init__(self, *looks: dict) -> None:
                super().__init__(looks[0])
                self.looks = list(looks)

            def items(self):
                return (self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]).items()

        server = self.false(SAVED)
        change = {"op": "delete", "collection": "a", "id": 7}
        with kind(server.url, MARKER) as client:
            client.write([change | {"expected": Late({"n": 1}, {})}])
            late = change | {"expected": Late({}, {"n": 1})}
            self.fails(lobsterdb.ConfigError, lambda: client.write([late]))
        [request] = server.requests
        self.assertEqual(body_of(request), {"changes": [change | {"expected": {"n": 1}}]})

    @both
    def test_a_parameter_is_the_checked_one(self, kind) -> None:
        server = self.false(OK)
        moment = datetime.datetime(2026, 1, 2, 3, tzinfo=Zone())
        link = lobsterdb.Param(Text("link x"), Number(7))
        with kind(server.url, MARKER) as client:
            client.query(Text("things"), Params(), zone=Text("UTC"))
            client.query("things", {Text("a"): Text("b"), "t": moment, "l": link, "n": Number(5)})
            for moment in (datetime.datetime.min, datetime.datetime.max):
                for hours in (-1, 1):
                    zone = datetime.timezone(datetime.timedelta(hours=hours))
                    if (moment.year == 1) == (hours == 1):
                        late = moment.replace(tzinfo=zone)
                        calls = [lambda m=late: client.query("a", {"t": m})]
                        change = {"op": "insert", "collection": "a", "record": {"t": late}}
                        calls.append(lambda c=change: client.write([c]))
                        for call in calls:
                            self.fails(lobsterdb.ConfigError, call)
        [first, second] = map(body_of, server.requests)
        self.assertEqual(first, {"query": "things", "params": {"a": 1}, "zone": "UTC"})
        params = {
            "a": "b",
            "t": {"type": "timestamp", "value": "2026-01-02T02:00:00Z"},
            "l": {"type": "link x", "value": "7"},
            "n": 5,
        }
        self.assertEqual(second["params"], params)

    @both
    def test_numbers_and_dates_are_the_checked_ones(self, kind) -> None:
        server = self.false(lambda one, _: OK if b"/v1/query" in one else SAVED)
        zone = datetime.timezone(datetime.timedelta(hours=1))

        def good() -> dict[str, object]:
            moment = Moment(2026, 1, 2, 3, tzinfo=zone)
            return {"d": Exact("1.50"), "t": moment, "y": Day(2026, 1, 2)}

        texts = {"d": "1.50", "t": "2026-01-02T02:00:00Z", "y": "2026-01-02"}
        with kind(server.url, MARKER) as client:
            client.query("things", good())
            client.write([{"op": "insert", "collection": "a", "record": good()}])
            client.write([{"op": "insert", "collection": "a", "record": Pairs()}])
            for wrong in (Exact("NaN"), Moment(2026, 1, 2)):
                change = {"op": "insert", "collection": "a", "record": {"d": wrong}}
                self.fails(lobsterdb.ConfigError, lambda w=wrong: client.query("a", {"d": w}))
                self.fails(lobsterdb.ConfigError, lambda c=change: client.write([c]))
            # The id is a number or a text, as before.
            change = {"op": "delete", "collection": "a", "id": Decimal(7)}
            self.fails(lobsterdb.ConfigError, lambda: client.write([change]))
        bodies = [body_of(request) for request in server.requests]
        params = bodies[0]["params"]
        self.assertEqual({name: one["value"] for name, one in params.items()}, texts)
        records = [body["changes"][0]["record"] for body in bodies[1:]]
        self.assertEqual(records, [texts, {"n": 1}])

    @both
    def test_a_file_the_token_and_a_path(self, kind) -> None:
        server = self.false(SAVED)
        with kind(server.url, Text(MARKER)) as client:
            client.upload_file(
                Text("a"), 1, Text("f"), name=Text("b"), content=b"x", media_type=Text("text/plain")
            )
            path = Path()
            self.fails(lobsterdb.ConfigError, lambda: client.download_file("a", 1, "f", to=path))
        [request] = server.requests
        self.assertNotIn(b"X: 1", request)
        self.assertIn(b"PUT /v1/file?collection=a&id=1&field=f HTTP/1.1\r\n", request)
        lines = ["Lobster-File-Name: b", "Content-Type: text/plain"]
        for line in [f"Authorization: Bearer {MARKER}", *lines]:
            self.assertIn(f"\r\n{line}\r\n".encode(), request)
        self.assertEqual(path.reads, 1)

    @both
    def test_the_values_of_edit_are_the_checked_ones(self, kind) -> None:
        read = answer(result([["7", "1"]], "int", "int", columns=["id", "n"]))
        server = self.false(lambda one, _: read if b"/v1/query" in one else SAVED)
        with kind(server.url, MARKER) as client:
            client.edit(Text("a"), 7, Names("n"), lambda _: Changing({Text("n"): Number(2)}))
        [query, write] = map(body_of, server.requests)
        self.assertEqual(query["query"], "a | where id = $id | select id, n")
        change = {"op": "update", "collection": "a", "id": 7, "expected": {"n": "1"}}
        self.assertEqual(write, {"changes": [{**change, "record": {"n": 2}}]})


if __name__ == "__main__":
    unittest.main()
