"""Reads the answer to an export: one line after the other, and never all of them at once."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import _decode
from ._http import Answer
from ._model import ProtocolError, ServerError, inner, too_large

if TYPE_CHECKING:
    from ._call import Call

# The server ends an export after 10 minutes.
MAX_TIME = 660.0
# The server stops at 8 MiB for a row.
MAX_LINE = 9 << 20


ALREADY_READ = "the rows come only one time. For another loop, start another export"


def names_of(columns: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(columns)) != len(columns):
        # A dictionary would lose one of the values.
        raise ProtocolError("duplicate_columns", operation="export")
    return columns


def _wrong(detail: str) -> ProtocolError:
    return inner(ProtocolError(detail=detail))


class ExportAnswer(Answer):
    """Has only the lines that nobody took yet. It gets new bytes only without a complete line."""

    def __init__(self, max_error: int, max_values: int, check: str) -> None:
        super().__init__(max_error, max_values, check, self._put)
        self._lines = bytearray()
        # The place of the first line feed.
        self._end = -1

    @property
    def is_ready(self) -> bool:
        return self._end >= 0 or self.is_done

    @property
    def is_empty(self) -> bool:
        return not self._lines

    def _check(self, more: int) -> None:
        # The rows have no limit together, but an error has the usual one.
        if self.status != 200:
            super()._check(more)

    def _put(self, part: bytes) -> None:
        start = len(self._lines)
        self._lines += part
        if self._end < 0:
            self._end = self._lines.find(b"\n", start)
            if (len(self._lines) if self._end < 0 else self._end) > MAX_LINE:
                raise too_large("bytes in one line", MAX_LINE, "Ask for fewer fields")

    def take(self) -> bytes | None:
        """Returns the next complete line without its line feed, or ``None``."""
        if self._end < 0:
            return None
        line = bytes(self._lines[: self._end])
        del self._lines[: self._end + 1]
        self._end = self._lines.find(b"\n")
        return line


class Rows:
    """The rows of an export. They are complete only when ``is_complete`` is true."""

    def __init__(self, answer: ExportAnswer) -> None:
        kind = answer.headers.get(b"content-type", b"").split(b";")[0].strip().lower()
        line = answer.take()
        if kind != b"application/x-ndjson" or line is None:
            raise _wrong("the answer is not an export")
        self.answer = answer
        head = self._object(line)
        self.columns, self.types = _decode.columns_of(head)
        self.is_complete = False
        # The call that made these rows, until it gives them to the program.
        self.call: Call[Any] | None = None
        self._count = 0
        self._has_end = False
        self._converters: list[tuple[int, Callable[[Any], Any]]] = [
            (at, convert)
            for at, kind in enumerate(self.types)
            if (convert := _decode.converter(kind)) is not None
        ]

    def take(self) -> list[Any] | None:
        """Returns the next row, or ``None`` at the end or when more bytes must come first."""
        while (line := self.answer.take()) is not None:
            if self._has_end:
                raise _wrong("the export has a line after its end")
            if line.startswith(b"["):
                self._count += 1
                return self._row(line)
            end = self._object(line)
            if end.get("end") is not True or type(end.get("rows")) is not int:
                raise _wrong("a line of the export is not a row and not the end")
            if end["rows"] != self._count:
                raise _wrong("the export has not as many rows as its end says")
            self._has_end = True
        if self.answer.is_done:
            if not self._has_end or not self.answer.is_empty:
                raise _wrong("the export has no end, so rows can be missing")
            self.is_complete = True
        return None

    def _row(self, line: bytes) -> list[Any]:
        row = _decode.read_json(line, self.answer.max_values, self._is_json)
        if type(row) is not list or len(row) != len(self.columns):
            raise _wrong("a row does not fit the columns")
        for at, convert in self._converters:
            _decode.convert_column([row], at, convert)
        return row

    def _is_json(self, _: Any, place: tuple[str | int, ...]) -> bool:
        """Is there a value of the type json? It is as the user wrote it."""
        at = place[0] if len(place) == 1 else None
        return type(at) is int and at < len(self.types) and self.types[at] == "json"

    def _object(self, line: bytes) -> dict[str, Any]:
        body = _decode.read_json(line, self.answer.max_values) if line.startswith(b"{") else None
        if type(body) is not dict:
            raise _wrong("a line of the export is not valid")
        if "error" in body:
            # The status was sent long before, so this line is the only sign of the error.
            code, message = _decode.error_of(body)
            error = ServerError(
                code, request_id=_decode.request_id(self.answer), server=message
            )
            raise inner(error)
        return body
