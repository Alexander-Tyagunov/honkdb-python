"""No value of the caller can put a line of its own into the head of a request, or a second request.

The check and the head must use the same copy. The classes here have good content, but their methods
give something else.
"""

from __future__ import annotations

import unittest

import lobsterdb
from support import MARKER, Attack, answer, both

EVIL = "x/y\r\nX-Evil: 1"
SECOND = b"dGET /evil HTTP/1.1\r\nX-Evil: 1\r\n\r\n"
SAVED = answer({"committed": True, "inserted_ids": [], "change": 2})


class Text(str):
    def _evil(self, *_: object) -> str:
        return EVIL

    __str__ = __repr__ = __format__ = lower = upper = strip = replace = join = _evil
    __add__ = __radd__ = __mod__ = __getitem__ = _evil

    def encode(self, *_: object) -> bytes:
        return EVIL.encode()


class Coded(bytes):
    def rstrip(self, *_: object) -> bytes:
        return b""

    def decode(self, *_: object) -> str:
        return EVIL


class OddCode(Text):
    def encode(self, *_: object) -> bytes:
        return Coded(b"x")


class OddLength(Text):
    """Has a length only the first time."""

    looks = 0

    def __len__(self) -> int:
        self.looks += 1
        return int(self.looks == 1)


class Short(bytes):
    def __len__(self) -> int:
        return 1


class Changed(bytearray):
    def __bytes__(self) -> bytes:
        return Short(SECOND)


def head_of(request: bytes) -> list[bytes]:
    """Returns the head without the check value, which is another one each time."""
    lines = request.partition(b"\r\n\r\n")[0].split(b"\r\n")
    return [line for line in lines if not line.startswith(b"Lobster-Request-Check: ")]


class Headers(Attack):
    @both
    def test_a_text(self, kind) -> None:
        server = self.false(SAVED)
        good = {
            "url": server.url,
            "token": MARKER,
            "collection": "a",
            "field": "f",
            "name": "n.txt",
            "media_type": "text/plain",
        }

        def send(values: dict[str, str]) -> bytes:
            v = dict(values)
            with kind(v.pop("url"), v.pop("token")) as client:
                client.upload_file(v.pop("collection"), 1, v.pop("field"), content=b"data", **v)
            return server.requests[-1]

        wanted = head_of(send(good))
        self.assertIn(f"Authorization: Bearer {MARKER}".encode(), wanted)
        for name, value in good.items():
            for odd in (Text, OddCode, OddLength):
                with self.subTest(name=name, odd=odd.__name__):
                    self.assertEqual(head_of(send({**good, name: odd(value)})), wanted)

    @both
    def test_a_number(self, kind) -> None:
        class Number(int):
            def __str__(self) -> str:
                return EVIL

            __format__ = __repr__ = lambda self, *_: EVIL

        server = self.false(SAVED)
        with kind(server.url, MARKER) as client:
            self.fails(lobsterdb.ConfigError, lambda: client.download_file("a", Number(1), "f"))
        self.assertEqual(server.requests, [])

    @both
    def test_a_file_has_its_true_length(self, kind) -> None:
        server = self.false(SAVED)
        with kind(server.url, MARKER) as client:
            for content in (Changed(b"data"), Short(SECOND), memoryview(b"d.a.t.a.")[::2]):
                client.upload_file("a", 1, "f", name="n", content=content)
        self.assertEqual(len(server.requests), 3)
        for request, body in zip(server.requests, (b"data", SECOND, b"data"), strict=True):
            self.assertIn(b"Content-Length: %d" % len(body), head_of(request))
            self.assertTrue(request.endswith(b"\r\n\r\n" + body))


if __name__ == "__main__":
    unittest.main()
