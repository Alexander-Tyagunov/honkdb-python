"""Reads one HTTP/1.1 answer from bytes, without a socket.

The sync and the async client share it. It is strict: an answer that two programs could read in two
ways is an error, because a wrong border between answers gives one caller the data of another.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable

from ._model import ProtocolError, inner, too_large

MAX_HEAD = 32 << 10
_MAX_EARLY = 4
_SHORT = 1 << 16
CHECK_FAILED = "request_check_failed"
_CHECK_DETAIL = (
    "the answer does not have the value of this request. "
    "The server must support Lobster-Request-Check"
)
_STATUS = re.compile(rb"HTTP/1\.1 ([1-5][0-9]{2})(?: [\t\x20-\x7e\x80-\xff]*)?")
_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_VALUE = re.compile(rb"[\t\x20-\x7e\x80-\xff]*")
_LENGTH = re.compile(rb"[0-9]{1,15}")
_CHUNK = re.compile(rb"([0-9A-Fa-f]{1,8})[ \t]*(?:;[\t\x20-\x7e]*)?")
# The headers of the contract without those of LobsterDB, and those that a proxy for TLS adds.
_USUAL = {
    b"cache-control",
    b"connection",
    b"content-disposition",
    b"content-length",
    b"content-security-policy",
    b"content-type",
    b"date",
    b"deprecation",
    b"keep-alive",
    b"retry-after",
    b"server",
    b"strict-transport-security",
    b"sunset",
    b"via",
    b"www-authenticate",
    b"x-content-type-options",
}
_KEEP_ALIVE = re.compile(rb"timeout=[0-9]{1,5}(?:, ?max=[0-9]{1,5})?", re.IGNORECASE)
_CHECK = b"lobster-request-check"
_SINGLE = {
    b"content-length",
    b"transfer-encoding",
    b"content-type",
    b"content-encoding",
    b"lobster-file-sha256",
}


def _wrong(detail: str) -> ProtocolError:
    return inner(ProtocolError(detail=detail))


class Answer:
    """Takes bytes with :meth:`feed` until ``is_done``. No bytes mean the end of the connection.

    ``check`` is the random value of the request. An answer without it can be the one to another
    request, so nothing of it is kept: no status, no header and no byte of the body.
    """

    def __init__(
        self,
        max_body: int,
        max_values: int,
        check: str,
        sink: Callable[[bytes], object] | None = None,
        is_file: bool = False,
    ) -> None:
        self.max_values = max_values
        self.check = check
        self.status = 0
        self.headers: dict[bytes, bytes] = {}
        self.is_done = False
        self.can_reuse = False
        self.is_cut = False
        self.size = 0
        # What the check before the parser found, and the end of the call on the steady clock.
        self.problem: str | None = None
        self.end_time: float | None = None
        self._max, self._is_file = max_body, is_file
        self._sink = sink
        # The hash grows with each part, because the end of a large file must not take long.
        self._hash = hashlib.sha256() if is_file else None
        # Not a list, because very small parts would need far more memory than their bytes.
        self._body = bytearray()
        self._buffer = bytearray()
        self._early = 0
        self._has_started = False
        # The bytes until the end of the body or of the chunk.
        self._left = 0
        self._step = self._head

    @property
    def is_ready(self) -> bool:
        """Can the caller go on? An export is ready with each complete line."""
        return self.is_done

    @property
    def body(self) -> bytes:
        return bytes(self._body)

    def has_hash(self, wanted: str) -> bool:
        """Is this the SHA-256 of the received file?"""
        return self._hash is not None and self._hash.hexdigest() == wanted

    def check_time(self) -> None:
        """Ends the work with an answer that needs too much time.

        A short answer never does. Thus this cannot hide that a write is saved.
        """
        if self.size > _SHORT and self.end_time is not None and time.monotonic() >= self.end_time:
            raise TimeoutError

    def feed(self, data: bytes) -> None:
        if not data:
            if not self._has_started:
                # The server closed the connection before it answered.
                raise ConnectionResetError
            self.is_cut = True
            raise _wrong("the answer is not complete")
        self._has_started = True
        self._buffer += data
        while not self.is_done and self._step():
            pass
        if self.is_done and self._buffer:
            # The server sent more than one answer to one request.
            self.can_reuse = False

    def _line(self, limit: int) -> bytes | None:
        end = self._buffer.find(b"\r\n", 0, limit)
        if end < 0:
            if len(self._buffer) >= limit:
                raise _wrong("a line of the answer is too long")
            return None
        line = bytes(self._buffer[:end])
        del self._buffer[: end + 2]
        return line

    def _head(self) -> bool:
        end = self._buffer.find(b"\r\n\r\n", 0, MAX_HEAD)
        if end < 0:
            if len(self._buffer) >= MAX_HEAD:
                raise _wrong("the head of the answer is too long")
            return False
        first, *lines = bytes(self._buffer[:end]).split(b"\r\n")
        del self._buffer[: end + 4]
        status = _STATUS.fullmatch(first)
        if status is None:
            raise _wrong("this is not an answer of HTTP/1.1")
        headers: dict[bytes, bytes] = {}
        checks = []
        is_double = False
        for line in lines:
            name, colon, value = line.partition(b":")
            name, value = name.lower(), value.strip(b" \t")
            if not colon or not _NAME.fullmatch(name) or not _VALUE.fullmatch(value):
                raise _wrong("a header of the answer is not valid")
            if name == _CHECK:
                checks.append(value)
            is_double = is_double or (name in headers and name in _SINGLE)
            headers[name] = value
        if status[1] < b"200":
            self._early += 1
            if status[1] == b"101" or self._early > _MAX_EARLY:
                raise _wrong("the answer does not start")
            return True
        if checks != [self.check.encode("ascii")]:
            raise inner(ProtocolError(CHECK_FAILED, detail=_CHECK_DETAIL))
        if is_double:
            raise _wrong("the answer has a header two times")
        self.status, self.headers = int(status[1]), headers
        # After any answer that LobsterDB does not send, the connection closes.
        self.can_reuse = len(self.headers) == len(lines) and self._is_usual()
        self._body_starts()
        return True

    def _is_usual(self) -> bool:
        return (
            self._early == 0
            and self.headers.get(b"connection", b"keep-alive").lower() == b"keep-alive"
            and _KEEP_ALIVE.fullmatch(self.headers.get(b"keep-alive", b"timeout=5")) is not None
            and self.headers.get(b"lobster-api-version") == b"1"
            and b"content-length" in self.headers
            # A later server can have more headers of its own. They say nothing about the borders.
            and all(name in _USUAL or name.startswith(b"lobster-") for name in self.headers)
        )

    def _body_starts(self) -> None:
        if self.headers.get(b"content-encoding", b"identity").lower() != b"identity":
            # The client never asks for compression, so a small answer cannot become a large one.
            raise _wrong("the answer is compressed")
        length = self.headers.get(b"content-length")
        coding = self.headers.get(b"transfer-encoding")
        if self.status in (204, 304):
            self.is_done = True
        elif coding is not None:
            if length is not None or coding.lower() != b"chunked":
                raise _wrong("the length of the answer is not clear")
            self._step = self._chunk_size
        elif length is None or not _LENGTH.fullmatch(length):
            raise _wrong("the answer has no valid length")
        else:
            self._left = int(length)
            self._check(self._left)
            self._step = self._plain
            self.is_done = self._left == 0

    def _check(self, more: int) -> None:
        if self.size + more > self._max:
            # A file cannot come in parts, so nothing helps there.
            advice = "" if self._is_file else "Ask for fewer rows, fields or entries"
            raise too_large("bytes", self._max, advice)

    def _take(self) -> bool:
        """Moves bytes to the body. Returns ``True`` when the body or the chunk is complete."""
        part = bytes(self._buffer[: self._left])
        del self._buffer[: len(part)]
        self._left -= len(part)
        self.size += len(part)
        if self._hash is not None:
            self._hash.update(part)
        # Only the answer that the caller asked for goes to the file of the caller.
        if self._sink is not None and self.status == 200:
            if part:
                self._sink(part)
        else:
            self._body += part
        return self._left == 0

    def _plain(self) -> bool:
        self.is_done = self._take()
        return False

    def _chunk_size(self) -> bool:
        line = self._line(256)
        if line is None:
            return False
        size = _CHUNK.fullmatch(line)
        if size is None:
            raise _wrong("a part of the answer has no valid length")
        self._left = int(size[1], 16)
        self._check(self._left)
        self._step = self._chunk if self._left else self._trailer
        return True

    def _chunk(self) -> bool:
        if self._left:
            if not self._buffer:
                return False
            if not self._take():
                return False
        if len(self._buffer) < 2:
            return False
        if self._buffer[:2] != b"\r\n":
            raise _wrong("a part of the answer has a wrong end")
        del self._buffer[:2]
        self._step = self._chunk_size
        return True

    def _trailer(self) -> bool:
        line = self._line(256)
        if line is None:
            return False
        if line:
            raise _wrong("the answer has headers at its end")
        self.is_done = True
        return False
