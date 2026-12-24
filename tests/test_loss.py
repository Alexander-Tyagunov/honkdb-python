"""A value goes out with all that it has, or the client refuses it."""

from __future__ import annotations

import array
import collections
import datetime
import enum
import fractions
import json
import sys
import tracemalloc
import unittest
from decimal import Decimal

import lobsterdb
from support import MARKER, OK, Attack, answer, both

SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})
HOUR = datetime.timedelta(hours=1)
UTC = datetime.UTC


class Fine(datetime.datetime):
    """As the Timestamp of pandas: a datetime with nanoseconds, and nine digits in its text."""

    nanosecond = 0

    @classmethod
    def of(cls, nanosecond: int, *parts: int, **more: object) -> Fine:
        found = cls(*parts, **more)
        found.nanosecond = nanosecond
        return found

    def isoformat(self, sep: str = "T", timespec: str = "auto") -> str:
        text = super().isoformat(sep, timespec)
        if not self.nanosecond:
            return text
        start, end = text[:19], text[26:] if self.microsecond else text[19:]
        return f"{start}.{self.microsecond:06}{self.nanosecond:03}{end}"


class Told(datetime.datetime):
    """Gives the texts of its list, one after the other."""

    texts: list[object] = []

    def isoformat(self, *_: object) -> str:
        return self.texts.pop(0)


class ToldDay(datetime.date):
    texts: list[object] = []
    isoformat = Told.isoformat


class Autumn(datetime.tzinfo):
    """The hour at the end of the summer time, that comes two times."""

    def utcoffset(self, when: datetime.datetime | None) -> datetime.timedelta:
        return HOUR if when is not None and when.fold else 2 * HOUR


class Color(enum.StrEnum):
    RED = "red"


class Level(enum.IntEnum):
    HIGH = 2**53 + 1


class Name(str):
    """Two names with the same text are not equal."""

    __slots__ = ()
    __eq__ = object.__eq__
    __hash__ = object.__hash__


class Digits(Decimal):
    pass


class Half:
    """As a number of another package: it is no number of Python, but it can become one."""

    def __float__(self) -> float:
        return 0.1

    def __int__(self) -> int:
        return 1

    __index__ = __int__


class Loss(Attack):
    def sent(self, kind, value: object) -> tuple[object, object]:
        """Returns the value as a parameter and as a value of a record."""
        server = self.false(lambda one, _: OK if b"/v1/query" in one else SAVED)
        with kind(server.url, MARKER) as client:
            client.query("things", {"v": value})
            client.write([{"op": "insert", "collection": "a", "record": {"v": value}}])
        bodies = [json.loads(one.partition(b"\r\n\r\n")[2]) for one in server.requests]
        param = bodies[0]["params"]["v"]
        plain = param["value"] if isinstance(param, dict) else param
        return plain, bodies[1]["changes"][0]["record"]["v"]

    def refused(self, kind, make, text: str = "") -> None:
        server = self.false(SAVED)
        with kind(server.url, MARKER) as client:
            record = {"op": "insert", "collection": "a", "record": {"v": 1}}
            for call in (
                lambda: client.query("things", {"v": make()}),
                lambda: client.query("things", {"v": [make()]}),
                lambda: client.write([{**record, "record": {"v": make()}}]),
                lambda: client.dry_run([{**record, "record": {"v": {"a": [make()]}}}]),
            ):
                error = self.fails(lobsterdb.ConfigError, call)
                self.assertIn(text, str(error))
                self.assertNotIn("2026", str(error))
        self.assertEqual(server.requests, [])

    @both
    def test_a_time_with_nanoseconds(self, kind) -> None:
        for zone in (None, UTC, datetime.timezone(-HOUR), Autumn()):
            for micro in (0, 5):
                for nano in (1, 100, 999):
                    moment = Fine.of(nano, 2026, 1, 2, 3, 4, 5, micro, tzinfo=zone)
                    self.refused(kind, lambda one=moment: one, "Round")

    @both
    def test_a_time_without_nanoseconds(self, kind) -> None:
        for zone, hour in ((UTC, 3), (datetime.timezone(-HOUR), 4), (Autumn(), 1)):
            for micro, end in ((0, ""), (120, ".000120")):
                moment = Fine.of(0, 2026, 1, 2, 3, 4, 5, micro, tzinfo=zone)
                text = f"2026-01-02T0{hour}:04:05{end}Z"
                self.assertEqual(self.sent(kind, moment), (text, text))
        self.refused(kind, lambda: Fine.of(0, 2026, 1, 2), "time")

    @both
    def test_the_hour_that_comes_two_times(self, kind) -> None:
        for cls in (datetime.datetime, Fine):
            for fold, hour in ((0, "00"), (1, "01")):
                moment = cls(2026, 10, 25, 2, 30, tzinfo=Autumn(), fold=fold)
                text = f"2026-10-25T{hour}:30:00Z"
                self.assertEqual(self.sent(kind, moment), (text, text))

    @both
    def test_the_own_text_of_a_class(self, kind) -> None:
        def told(text: object, then: object = "x") -> Told:
            moment = Told(2026, 1, 2, 3, tzinfo=UTC)
            moment.texts = [text, text, then]
            return moment

        good = (
            "2026-01-02T03:00:00+00:00",
            "2026-01-02 03:00:00Z",
            "2026-01-02T03:00:00.000+00:00",
            "2026-01-02T03:00:00.000000000Z",
            "2026-01-02T04:00:00+01:00",
        )
        for text in good:
            wanted = "2026-01-02T03:00:00Z"
            self.assertEqual(self.sent(kind, told(text)), (wanted, wanted), text)
        wrong = (
            "2026-01-02T03:00:00.000000001Z",
            "2026-01-02T03:00:00,000000001Z",
            "2026-01-02T03:00:00.0000001Z",
            "2026-01-02T03:00:00",
            "2026-01-02T03:00:01Z",
            "12026-01-02T03:00:00Z",
            "2 January 2026",
            "",
            None,
            5,
        )
        for text in wrong:
            self.refused(kind, lambda t=text: told(t), "Round")
        for text in ("2026-01-02", "2026-01-03", "2 January", None):
            day = ToldDay(2026, 1, 2)
            day.texts = [text] * 2
            if text == "2026-01-02":
                self.assertEqual(self.sent(kind, day), (text, text))
            else:
                self.refused(kind, lambda d=day, t=text: setattr(d, "texts", [t]) or d, "Round")

    @both
    def test_the_text_changes_between_calls(self, kind) -> None:
        texts = ["2026-01-02T03:00:00+00:00", "2026-01-02T03:00:00.000000001+00:00"]
        server = self.false(OK)
        with kind(server.url, MARKER) as client:
            moment = Told(2026, 1, 2, 3, tzinfo=UTC)
            moment.texts = list(texts)
            client.query("things", {"v": moment})
            # The client asked one time, and sent the copy.
            self.assertEqual(moment.texts, texts[1:])
            self.fails(lobsterdb.ConfigError, lambda: client.query("things", {"v": moment}))
        [request] = server.requests
        self.assertIn(b'"value":"2026-01-02T03:00:00Z"', request)

    @both
    def test_numbers_and_texts(self, kind) -> None:
        many = "1234567890123456789012345678901234567890.000000000000000000000000000001"
        for value, wanted in (
            (Digits(many), many),
            (Digits("-0.10"), "-0.10"),
            (Color.RED, "red"),
            (Level.HIGH, 2**53 + 1),
            (True, True),
            (type("Double", (float,), {})(0.1), 0.1),
        ):
            with self.subTest(type=type(value).__name__):
                self.assertEqual(self.sent(kind, value), (wanted, wanted))

    @both
    def test_what_is_no_value_of_python(self, kind) -> None:
        for make in (
            Half,
            lambda: 1j,
            lambda: fractions.Fraction(1, 3),
            lambda: datetime.time(1, 2, 3),
            lambda: HOUR,
            lambda: b"a",
            lambda: bytearray(b"a"),
            lambda: memoryview(b"a"),
            lambda: Digits("NaN"),
        ):
            self.refused(kind, make)

    @both
    def test_two_names_with_the_same_text(self, kind) -> None:
        server = self.false(SAVED)
        twice = {Name("a"): 1, Name("a"): 2}
        self.assertEqual(len(twice), 2)
        change = {"op": "insert", "collection": "a", "record": twice}
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ConfigError, lambda: client.query("things", twice))
            self.fails(lobsterdb.ConfigError, lambda: client.write([change]))
            client.write([{**change, "record": collections.OrderedDict(b=1, a=2)}])
        self.assertIn(b'"record":{"b":1,"a":2}', server.requests[0])

    @both
    def test_the_bytes_of_a_file(self, kind) -> None:
        numbers = array.array("H", [1, 2, 513])
        whole = numbers.tobytes()
        table = memoryview(bytes(range(12))).cast("B", [3, 4])
        server = self.false(SAVED)
        contents = [
            (memoryview(numbers), whole),
            (memoryview(numbers)[::2], whole[:2] + whole[4:]),
            (table, bytes(range(12))),
            (bytearray(b"a\0b"), b"a\0b"),
            (type("Own", (bytes,), {})(b"a\0"), b"a\0"),
            (memoryview(b""), b""),
        ]
        with kind(server.url, MARKER) as client:
            for content, _ in contents:
                client.upload_file("a", 1, "f", name="n", content=content)
            for wrong in (numbers, "a", [1], Half()):
                self.fails(
                    lobsterdb.ConfigError,
                    lambda c=wrong: client.upload_file("a", 1, "f", name="n", content=c),
                )
        self.assertEqual(len(server.requests), len(contents))
        for request, (_, wanted) in zip(server.requests, contents, strict=True):
            self.assertEqual(request.partition(b"\r\n\r\n")[2], wanted)
            self.assertIn(b"Content-Length: %d\r\n" % len(wanted), request)

    @both
    def test_the_size_of_a_file_comes_before_the_copy(self, kind) -> None:
        server = self.false(SAVED)
        with kind(server.url, MARKER) as client:

            def send(content: object) -> None:
                client.upload_file("a", 1, "f", name="n", content=content)

            most = 25 << 20
            large = bytearray(60 << 20)
            for content in (large, memoryview(large)[::2], memoryview(large)[: most + 1]):
                code = None
                tracemalloc.start()
                try:
                    send(content)
                except lobsterdb.ConfigError as error:
                    # Not ``fails``, because it makes a text of each variable.
                    code = error.code
                finally:
                    _, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                self.assertEqual(code, "too_large")
                self.assertLess(peak, 1 << 20)
            # The client does not hold the buffer after the call, so it can change its size.
            own = bytearray(most + 1)
            self.fails(lobsterdb.ConfigError, lambda: send(own))
            own.clear()
            closed = memoryview(b"data")
            closed.release()
            self.fails(lobsterdb.ConfigError, lambda: send(closed))

            class Refuses(bytes):
                def __buffer__(self, _: int) -> memoryview:
                    raise BufferError(MARKER)

            # Python 3.11 does not call this method.
            if sys.version_info >= (3, 12):
                self.fails(lobsterdb.ConfigError, lambda: send(Refuses(b"data")))
        self.assertEqual(server.requests, [])


if __name__ == "__main__":
    unittest.main()
