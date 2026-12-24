"""One change of a record that no other program can overwrite: read, run a function, write."""

from __future__ import annotations

import dataclasses
import functools
import inspect
import json
import random
import re
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import _decode, _requests
from ._http import Answer
from ._model import (
    ConfigError,
    ProtocolError,
    RecordChangedError,
    RequestError,
    RequestTimeout,
    WriteResult,
)
from ._settings import check_time

Change = Callable[[dict[str, Any]], Mapping[str, Any] | None]

MAX_RUNS = 5
# LobsterQuery gives these words a meaning, also in capital letters.
_RESERVED = frozenset("id and or not in contains starts_with true false null desc".split())
_SPACE = re.compile(r"[ \t\n\r]*")
_START = b'{"changes":[{'


def _is_name(value: object) -> bool:
    """Can this be the name of a collection or a field? Such a name cannot change a query."""
    return (
        isinstance(value, str)
        and (value[:1] == "_" or value[:1].isalpha())
        and all(one == "_" or unicodedata.category(one)[0] in "LMN" for one in value)
        and len(value.encode("utf-8")) <= 100
        and value.lower() not in _RESERVED
    )


def _refuse(detail: str) -> ConfigError:
    return ConfigError(operation="edit", detail=detail)


def _too_late() -> RequestTimeout:
    return RequestTimeout(operation="edit", detail="nothing was saved")


@dataclass(frozen=True, slots=True)
class Read:
    """The fields of the record. ``sources`` has the JSON of each value as the server wrote it."""

    types: tuple[str, ...]
    is_found: bool
    values: dict[str, Any] = field(repr=False)
    sources: dict[str, str] = field(repr=False)


def _parts(text: str, at: int) -> Iterator[tuple[str | None, int, int]]:
    """Gives the name and the place of each value in the list or object that starts at ``at``.

    The text is valid JSON, because :func:`_decode.result` already read it.
    """

    def skip(place: int) -> int:
        found = _SPACE.match(text, place)
        return found.end() if found else place

    decoder = json.JSONDecoder()
    is_object = text[at] == "{"
    at = skip(at + 1)
    while text[at] not in "]}":
        name = None
        if is_object:
            name, at = decoder.raw_decode(text, at)
            at = skip(skip(at) + 1)
        _, end = decoder.raw_decode(text, at)
        yield name, at, end
        at = skip(end)
        if text[at] == ",":
            at = skip(at + 1)


def _read(answer: Answer, *, fields: tuple[str, ...]) -> Read:
    found = _decode.result(answer)
    if found.columns != fields or len(found.rows) > 1:
        raise ProtocolError(detail="the answer has not the fields of one record")
    if not found.rows:
        return Read(found.types, False, {}, {})
    text = answer.body.decode("utf-8")
    [rows] = [at for name, at, _ in _parts(text, text.index("{")) if name == "rows"]
    [row] = [at for _, at, _ in _parts(text, rows)]
    sources = [text[at:end] for _, at, end in _parts(text, row)]
    return Read(
        found.types,
        True,
        dict(zip(fields, found.rows[0], strict=True)),
        dict(zip(fields, sources, strict=True)),
    )


class Edit:
    """The steps of one call. The clients send the requests and wait."""

    def __init__(
        self,
        collection: str,
        id: int,
        fields: Sequence[str],
        change: Change,
        reason: str | None,
        timeout: float,
    ) -> None:
        self._end = time.monotonic() + check_time(timeout)
        if not _is_name(collection):
            raise _refuse("this is not the name of a collection")
        if isinstance(fields, str | bytes) or not isinstance(fields, Sequence) or not fields:
            raise _refuse("fields must be a list with at least one name")
        if not all(_is_name(name) for name in fields):
            raise _refuse("fields has a text that is not the name of a field, or it has id")
        if len(set(fields)) != len(fields):
            raise _refuse("fields has the same name two times")
        if not callable(change):
            raise _refuse("change must be a function")
        self._place = {"collection": collection, "id": _requests.whole(id, "id")}
        self._fields = tuple(fields)
        self._change, self._reason = change, reason
        self._runs = 0

    def left(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0:
            raise _too_late()
        return left

    def read(self) -> _requests.Request[Read]:
        # The names were checked. The id is a value, so it goes into the parameters.
        names = ", ".join(self._fields)
        text = f"{self._place['collection']} | where id = $id | select {names}"
        query = _requests.query(text, {"id": self._place["id"]}, 1, None)
        return _requests.Request(
            "edit",
            query.method,
            query.target,
            functools.partial(_read, fields=self._fields),
            query.body,
        )

    def write(self, read: Read) -> _requests.Request[WriteResult] | None:
        """Runs the function. Returns the write, or ``None`` when there is nothing to write."""
        if not read.is_found:
            raise RequestError("record_not_found", operation="edit")
        for name, kind in zip(self._fields, read.types, strict=True):
            if not _requests.PARAM_TYPE.fullmatch(kind) or read.sources[name][0] in "[{":
                raise _refuse(f"edit cannot compare the field {name}, because of its type")
        found: object = self._change(read.values)
        if inspect.isawaitable(found):
            if inspect.iscoroutine(found):
                # Python would else write a warning that nobody waited for it.
                found.close()
            raise _refuse("change must be a usual function and not an async one")
        if found is None:
            return None
        if not isinstance(found, Mapping):
            raise _refuse("change must return a dictionary with the new values, or None")
        record = dict(found)
        if not record:
            return None
        if not all(name in self._fields for name in record):
            # The name stays out of the text, because the function can make it from a value.
            raise _refuse("change returned a field that is not in fields")
        update = {"op": "update", **self._place, "record": record}
        request = _requests.write([update], self._reason, "edit")
        # The old values go in as the server wrote them. A value of Python could have lost digits.
        old = ",".join(f"{json.dumps(name)}:{read.sources[name]}" for name in self._fields)
        body = _START + b'"expected":{' + old.encode("utf-8") + b"},"
        body += (request.body or b"").removeprefix(_START)
        return dataclasses.replace(request, body=_requests.checked_size("edit", body))

    def wait(self, error: RecordChangedError) -> float:
        """Returns the time until the next run, or raises an error when there is none."""
        self._runs += 1
        if self._runs >= MAX_RUNS:
            raise error
        # Programs that met one time would else meet again.
        wait = random.uniform(0, 0.01 * 2**self._runs)
        if wait >= self.left():
            raise _too_late()
        return wait
