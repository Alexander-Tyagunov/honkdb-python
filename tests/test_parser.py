"""Random bytes for the two functions that read what a server sends."""

from __future__ import annotations

import json
import os
import random
import re
import socket
import time
import unittest

import lobsterdb
from lobsterdb import ProtocolError
from lobsterdb._decode import MAX_DEPTH, problem_of, read_json
from lobsterdb._http import Answer
from support import MARKER, Attack, both, check_of

MAX_VALUES = 2_000_000
ROUNDS = int(os.environ.get("LOBSTER_ROUNDS", "20000"))
SEED = int(os.environ.get("LOBSTER_SEED", "1"))
CHECK = "0123456789abcdef" * 2
CHECK_LINE = f"Lobster-Request-Check: {CHECK}\r\n".encode()
FIRST = b"HTTP/1.1 200 OK\r\n" + CHECK_LINE
LENGTH = b"Content-Length: 5\r\n"
CHUNKED = b"Transfer-Encoding: chunked\r\n"
GOOD = {
    FIRST + LENGTH + b"\r\nhello": (200, b"hello"),
    FIRST + CHUNKED + b"\r\n3\r\nabc\r\n2;x\r\nde\r\n0\r\n\r\n": (200, b"abcde"),
    b"HTTP/1.1 100 Continue\r\n\r\n"
    b"HTTP/1.1 503 Busy\r\n" + CHECK_LINE + b"Content-Length: 0\r\nRetry-After: 5\r\n\r\n": (
        503,
        b"",
    ),
    b"HTTP/1.1 304 No\r\n" + CHECK_LINE + b"\r\n": (304, b""),
}
HOSTILE = {
    "two lengths": FIRST + LENGTH + b"Content-Length: 6\r\n\r\nhello!",
    "one length two times": FIRST + LENGTH + LENGTH + b"\r\nhello",
    "a length and chunks": FIRST + LENGTH + CHUNKED + b"\r\n5\r\nhello\r\n0\r\n\r\n",
    "no length": FIRST + b"\r\nhello",
    "two codings": FIRST + b"Transfer-Encoding: gzip, chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n",
    "a header at the end": FIRST + CHUNKED + b"\r\n5\r\nhello\r\n0\r\nA: b\r\n\r\n",
    "a line that continues": FIRST + LENGTH + b"X: a\r\n b\r\n\r\nhello",
    "a space before the colon": FIRST + b"Content-Length : 5\r\n\r\nhello",
    "LF after a header": FIRST + b"Content-Length: 5\nX: 1\r\n\r\nhello",
    "LF after the first line": b"HTTP/1.1 200 OK\n" + CHECK_LINE + LENGTH + b"\r\nhello",
    "LF after the size of a chunk": FIRST + CHUNKED + b"\r\n5\nhello\r\n0\r\n\r\n",
    "CR in a header": FIRST + b"X: a\rb\r\n" + LENGTH + b"\r\nhello",
    "HTTP/1.0": b"HTTP/1.0 200 OK\r\n" + CHECK_LINE + LENGTH + b"\r\nhello",
    "two types": FIRST + LENGTH + b"Content-Type: a\r\nContent-Type: b\r\n\r\nhello",
    "a long head": FIRST + b"X: " + b"a" * 33_000 + b"\r\n" + LENGTH + b"\r\nhello",
    "a length with a sign": FIRST + b"Content-Length: +5\r\n\r\nhello",
    "an unknown status": b"HTTP/1.1 900 OK\r\n" + CHECK_LINE + LENGTH + b"\r\nhello",
}


def strictly(data: bytes) -> tuple[int, bytes] | None:
    """Reads complete bytes as RFC 9112 says, without its exceptions for old programs."""
    while True:
        found = re.match(rb"HTTP/1\.1 ([1-5]\d\d)(?: [^\r\n]*)?\r\n((?:[^\r\n]+\r\n)*)\r\n", data)
        if not found:
            return None
        data = data[found.end() :]
        status, headers = int(found[1]), found[2].lower()
        if status >= 200:
            break
    if status in (204, 304):
        return status, b""
    if size := re.search(rb"^content-length:[\t ]*(\d+)[\t ]*\r$", headers, re.M):
        return (status, data[: int(size[1])]) if len(data) >= int(size[1]) else None
    if not re.search(rb"^transfer-encoding:[\t ]*chunked[\t ]*\r$", headers, re.M):
        return None
    body = b""
    while chunk := re.match(rb"([0-9A-Fa-f]+)[\t ]*(?:;[^\r\n]*)?\r\n", data):
        end = chunk.end() + int(chunk[1], 16)
        if data[end : end + 2] != b"\r\n":
            return None
        body += data[chunk.end() : end]
        data = data[end + 2 :]
        if end == chunk.end():
            return status, body
    return None


def parse(parts: list[bytes]) -> tuple[object, ...]:
    answer = Answer(1000, 1000, CHECK)
    try:
        for part in parts:
            if answer.is_done:
                break
            answer.feed(part)
    except ProtocolError:
        return ("refused",)
    return (answer.is_done, answer.status, answer.body if answer.is_done else None)


def depth(text: str) -> int:
    """Counts the levels in a simple way, to compare with the fast function."""
    level = most = 0
    is_text = is_escaped = False
    for c in text:
        if is_escaped:
            is_escaped = False
        elif is_text:
            is_escaped, is_text = c == "\\", c != '"'
        elif c == '"':
            is_text = True
        elif c in "[{":
            level += 1
            most = max(most, level)
        elif c in "]}":
            level -= 1
    return most


class Parser(Attack):
    def test_each_cut_gives_the_same(self) -> None:
        for data, expected in GOOD.items():
            for cut in range(len(data) + 1):
                got = parse([data[:cut], data[cut:]] if 0 < cut < len(data) else [data])
                self.assertEqual(got, (True, *expected), (cut, data))
        for name, data in HOSTILE.items():
            for cut in range(1, len(data)):
                # Its end is the end of the connection.
                got = parse([data[:cut], data[cut:], b""])
                self.assertEqual(got, ("refused",), (name, cut))

    def test_changed_answers_are_read_strictly_or_refused(self) -> None:
        chance = random.Random(SEED)
        seeds = [*GOOD, *(data for data in HOSTILE.values() if len(data) < 1000)]
        accepted = 0
        for turn in range(ROUNDS):
            data = bytearray(chance.choice(seeds))
            for _ in range(chance.randrange(4)):
                at = chance.randrange(len(data))
                byte = chance.choice(b"\r\n:;,0159afHx \t\x00\xff")
                kind = chance.randrange(3)
                if kind == 0:
                    del data[at]
                elif kind == 1:
                    data[at] = byte
                else:
                    data.insert(at, byte)
            shown = f"seed {SEED}, round {turn}: {bytes(data)!r}"
            whole = parse([bytes(data)])
            # The size of the parts must not change the meaning.
            self.assertEqual(whole, parse([bytes([byte]) for byte in data]), shown)
            if whole[0] is True:
                accepted += 1
                self.assertEqual(whole[1:], strictly(bytes(data)), shown)
        self.assertGreater(accepted, ROUNDS // 20)

    @both
    def test_each_client_reads_each_cut(self, kind) -> None:
        body = b'{"error":{"code":"x","message":"%d"}}'
        answers = []
        for coding in (
            b"Content-Length: %d\r\n\r\n%s",
            CHUNKED + b"\r\n%x\r\n%s\r\n0\r\n\r\n",
        ):
            head = b"HTTP/1.1 400 No\r\nContent-Type: application/json\r\n"
            head += b"Lobster-Api-Version: 1\r\nLobster-Request-Check: %s\r\n"
            answers.append(
                lambda check, text, start=head + coding: start % (check, len(text), text)
            )
        # Each answer has its own number, so an answer with bytes of another one is found.
        size = len(answers[1](b"0" * 32, body % 1000))
        jobs = [(make, cut) for make in answers for cut in range(1, size)]
        waiting = []

        def reply(request: bytes, count: int) -> bytes:
            make, cut = jobs[count - 1]
            data = make(check_of(request), body % (1000 + count))
            waiting.append(data[cut:])
            return data[:cut]

        def rest(connection: socket.socket) -> None:
            time.sleep(0.0005)
            connection.sendall(waiting.pop())

        server = self.false(reply, extra=rest, has_check=False)
        with kind(server.url, MARKER) as client:
            for count in range(1, len(jobs) + 1):
                error = self.fails(lobsterdb.RequestError, lambda: client.query("x"))
                self.assertEqual(error.server_message().message, str(1000 + count))
        # The answers in chunks are not usual, so each one closes its connection.
        self.assertEqual(server.connections, size - 1)

    def test_the_depth_agrees_with_a_simple_count(self) -> None:
        chance = random.Random(2)
        pieces = ['"', "\\", "[", "]", "{", "}", "a", " "]

        def value(level: int) -> object:
            kind = chance.randrange(4) if level else 0
            if kind == 1:
                return [value(level - 1) for _ in range(chance.randrange(4))]
            if kind == 2:
                return {text(): value(level - 1) for _ in range(chance.randrange(4))}
            return chance.choice([None, True, 1.5, text()])

        def text() -> str:
            return "".join(chance.choices(pieces, k=chance.randrange(6)))

        for _ in range(ROUNDS // 4):
            shallow = json.dumps(value(6))
            self.assertIsNone(problem_of(shallow.encode(), MAX_VALUES), shallow)
            extra = chance.choice([MAX_DEPTH - 8, MAX_DEPTH, MAX_DEPTH + 1])
            # Lists and objects one after the other, which must also count as one level each.
            around = "".join(chance.choice(["[", '{"a":']) for _ in range(extra))
            ends = "".join("]" if one == "[" else "}" for one in re.findall(r"[\[{]", around)[::-1])
            deep = around + shallow + ends
            is_fine = problem_of(deep.encode(), MAX_VALUES) is None
            self.assertEqual(is_fine, depth(deep) <= MAX_DEPTH, deep)

    def test_the_counts_agree_with_a_full_parse(self) -> None:
        chance = random.Random(4)
        pieces = ['"', "\\", '\\"', "\\\\", "[", "]", "{", "}", ",", ":", "a", "\n", "é", "\u2028"]

        def text() -> str:
            return "".join(chance.choices(pieces, k=chance.randrange(8)))

        def value(level: int) -> object:
            kind = chance.randrange(4) if level else 0
            if kind == 1:
                return [value(level - 1) for _ in range(chance.randrange(5))]
            if kind == 2:
                return {text(): value(level - 1) for _ in range(chance.randrange(5))}
            return chance.choice([None, 7, text(), text(), text()])

        def count(one: object) -> tuple[int, int]:
            """Returns the number of commas and of lists and objects, from the parsed value."""
            if not isinstance(one, list | dict):
                return 0, 0
            parts = [count(part) for part in (one.values() if isinstance(one, dict) else one)]
            commas = max(len(one) - 1, 0) + sum(part[0] for part in parts)
            return commas, 1 + sum(part[1] for part in parts)

        for _ in range(ROUNDS):
            is_ascii = chance.random() < 0.5
            spaces = chance.choice([None, 1])
            data = json.dumps(value(5), ensure_ascii=is_ascii, indent=spaces).encode()
            commas, containers = count(json.loads(data))
            most = chance.choice([1, 4, 8, 40, commas, commas + 1, containers * 4]) or 1
            is_large = containers > max(most // 4, 1)
            problem = "values" if commas >= most else "containers" if is_large else None
            self.assertEqual(problem_of(data, most), problem, data)
            # A cut or changed text gives an error of this package, or the value of the parser.
            broken = bytearray(data[: chance.randrange(len(data) + 1)])
            if broken and chance.random() < 0.5:
                broken[chance.randrange(len(broken))] = chance.choice(b'"\\[]{},:')
            try:
                expected = json.loads(broken.decode())
            except ValueError:
                expected = ProtocolError
            try:
                got = read_json(bytes(broken), MAX_VALUES, lambda *_: True)
            except ProtocolError as error:
                self.assertEqual(error.code, "invalid_answer")
                got = ProtocolError
            self.assertEqual(got, expected, bytes(broken))

    def test_the_number_of_values_has_a_limit(self) -> None:
        # The list around them also counts.
        lists = MAX_VALUES // 4 - 1
        many, deep = r"values .*limit 2,000,000.*max_values", r"lists .*limit 500,000.*max_values"
        kinds = ((b"0", MAX_VALUES, many), (b"[]", lists, deep), (b"{}", lists, deep))
        for one, most, text in kinds:
            data = b"[" + b",".join([one] * most) + b"]"
            self.assertEqual(len(read_json(data, MAX_VALUES)), most)
            with self.assertRaisesRegex(ProtocolError, "answer_too_large.*" + text):
                read_json(data[:-1] + b"," + one + b"]", MAX_VALUES)
            more = read_json(data[:-1] + b"," + one + b"]", MAX_VALUES + 4)
            self.assertEqual(len(more), most + 1)
        # Commas and brackets in a text are not values.
        text = ", [ { \\ \" " * (MAX_VALUES // 2)
        self.assertEqual(read_json(json.dumps([text, "\\"]).encode(), MAX_VALUES), [text, "\\"])

    def test_random_json_gives_data_or_one_kind_of_error(self) -> None:
        chance = random.Random(3)
        for _ in range(ROUNDS):
            data = bytes(chance.choices(b'[]{}":,\\u0129eE-+.tnN \xc3\xa9\x00', k=20))
            try:
                expected = json.loads(data.decode("utf-8"))
            except ValueError:
                expected = None
            try:
                read_json(data, MAX_VALUES)
            except ProtocolError:
                # Python also reads NaN and Infinity, which are not JSON.
                self.assertTrue(expected is None or "N" in str(expected).upper(), data)


if __name__ == "__main__":
    unittest.main()
