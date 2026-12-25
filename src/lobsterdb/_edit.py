"""One change of a record that no other program can overwrite: read, run a function, write."""

from __future__ import annotations

import dataclasses
import functools
import inspect
import json
import os
import random
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import _clock, _decode, _fork, _requests
from ._http import Answer
from ._model import (
    ConfigError,
    ProtocolError,
    RecordChangedError,
    RequestError,
    RequestTimeout,
    WriteResult,
    inner,
)
from ._settings import check_time

Change = Callable[[dict[str, Any]], Mapping[str, Any] | None]

MAX_RUNS = 5
# LobsterQuery has no quotes for a name, so only these texts can go into a query. The list has each
# control character and each white space of Unicode. The server decides about all other letters.
_NAME = re.compile(
    r"(?![0-9])[^\x00-/:-@\[-^`{-\xa0"
    r"\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ud800-\udfff]+"
)
# These words are something else than a name in their place of the query.
_NO_COLLECTION = re.compile("select|from", re.ASCII | re.IGNORECASE)
_NO_FIELD = re.compile("(?-i:id)|not|true|false|null", re.ASCII | re.IGNORECASE)
_SPACE = re.compile(r"[ \t\n\r]*")
_START = b'{"changes":[{'


def _is_name(value: object, refused: re.Pattern[str]) -> bool:
    """Does the query read this text as one name, and as nothing else?"""
    return (
        isinstance(value, str)
        and _NAME.fullmatch(value) is not None
        and len(value.encode("utf-8")) <= 100
        and refused.fullmatch(value) is None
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


def _read(answer: Answer, *, id: object, fields: tuple[str, ...]) -> Read:
    found = _decode.result(answer)
    if found.columns != ("id", *fields) or [row[0] for row in found.rows] not in ([], [id]):
        raise inner(ProtocolError(detail="the answer has not the fields of one record"))
    types = found.types[1:]
    if not found.rows:
        return Read(types, False, {}, {})
    text = answer.body.decode("utf-8")
    [rows] = [at for name, at, _ in _parts(text, text.index("{")) if name == "rows"]
    [row] = [at for _, at, _ in _parts(text, rows)]
    sources = [text[at:end] for _, at, end in _parts(text, row)][1:]
    return Read(
        types,
        True,
        dict(zip(fields, found.rows[0][1:], strict=True)),
        dict(zip(fields, sources, strict=True)),
    )


class Edit:
    """The steps of one call. The clients send the requests and wait."""

    def __init__(
        self,
        process: int,
        collection: str,
        id: int,
        fields: Sequence[str],
        change: Change,
        reason: str | None,
        timeout: float,
    ) -> None:
        self._time_limit, self._start = check_time(timeout), _clock.now()
        self.process = process
        # Copies, because an object of the caller could give another value the second time.
        collection = _requests.exact(collection)
        names: tuple[str, ...] = ()
        if isinstance(fields, Sequence) and not isinstance(fields, str | bytes):
            names = tuple(_requests.exact(name) for name in fields)
        if not _is_name(collection, _NO_COLLECTION):
            raise _refuse("edit cannot use this name of a collection")
        if not names:
            raise _refuse("fields must be a list with at least one name")
        if not all(_is_name(name, _NO_FIELD) for name in names):
            raise _refuse("fields has a name that edit cannot use")
        if len(set(names)) != len(names):
            raise _refuse("fields has the same name two times")
        if not callable(change):
            raise _refuse("change must be a function")
        self._place = {"collection": collection, "id": _requests.whole(id, "id")}
        self._fields = names
        self._change, self._reason = change, _requests.exact(reason)
        self._runs = 0

    def left(self) -> float:
        if os.getpid() != self.process:
            # The other process goes on, and two would make the change two times.
            raise ConfigError("other_process", operation="edit", detail=_fork.DETAIL)
        # Both clocks count, because a computer that slept must not send an old write.
        left = self._time_limit - _clock.passed(self._start)
        if left <= 0:
            raise _too_late()
        return left

    def read(self) -> _requests.Request[Read]:
        # The names were checked. The id is a value, so it goes into the parameters.
        names = ", ".join(("id", *self._fields))
        text = f"{self._place['collection']} | where id = $id | select {names}"
        query = _requests.query(text, {"id": self._place["id"]}, 1, None)
        return _requests.Request(
            "edit",
            query.method,
            query.target,
            functools.partial(_read, id=self._place["id"], fields=self._fields),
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
        record = {_requests.exact(name): value for name, value in found.items()}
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
