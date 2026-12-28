"""Makes the request of each operation, and checks all that the caller gave."""

from __future__ import annotations

import datetime
import functools
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Generic, TypeVar, cast
from urllib.parse import quote

from . import _decode, _export
from ._http import Answer
from ._model import (
    BackupResult,
    ConfigError,
    ContentResult,
    Download,
    DryRunResult,
    HistoryPage,
    LoadDryRun,
    LoadResult,
    Missing,
    NoFile,
    Param,
    PatternResult,
    RecallResult,
    Ref,
    Result,
    SavedNote,
    Schema,
    ServerInfo,
    Vector,
    WriteResult,
)

T = TypeVar("T")

MAX_REQUEST = 4 << 20
MAX_FILE = 25 << 20
# No server takes more. It can have a smaller limit.
MAX_LOAD = 256 << 20
# The server stops at 16 MiB. The rest is for the end of the answer.
MAX_ANSWER = 17 << 20
MAX_ID = (1 << 63) - 1
_ID = re.compile("0|[1-9][0-9]{0,18}")
_NAME = re.compile(r"\w{1,255}")
_HASH = re.compile("[0-9a-f]{64}")
_PART = "[A-Za-z0-9!#$&^_.+-]{1,127}"
_MEDIA_TYPE = re.compile(f"{_PART}/{_PART}(?:; ?charset=[A-Za-z0-9-]{{1,40}})?")
PARAM_TYPE = re.compile(
    "string|int|float|decimal|bool|date|timestamp|appointment|choice|money [A-Z]{3}|link .+"
)
# More than the microseconds of Python, as in the text of a class with nanoseconds.
_ZEROS = re.compile(r"([.,][0-9]{6})0+(?![0-9])")
_FINER = re.compile(r"[.,][0-9]{7}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


@dataclass(frozen=True, slots=True)
class Request(Generic[T]):
    """One operation. It can have data, so ``repr`` does not show it."""

    operation: str
    method: str
    target: str
    decode: Callable[[Answer], T]
    body: bytes | None = None
    content_type: str = "application/json"
    file_name: str | None = None
    # The hash of the file that the field must have now.
    expected_file: str | None = None
    changes_data: bool = False
    has_token: bool = True
    can_retry: bool = True
    # The server can know the write again by a key.
    takes_key: bool = False
    # A look at the server. It must show a stopped or a busy server at once.
    is_look: bool = False
    is_file: bool = False
    # The program takes the rows one after the other, while the answer arrives.
    is_export: bool = False
    max_answer: int = MAX_ANSWER

    def __repr__(self) -> str:
        return f"Request({self.operation})"

    def head(self, authority: str, check: str) -> bytes:
        """Returns the head without the token and without the empty line at its end."""
        lines = [
            f"{self.method} {self.target} HTTP/1.1",
            f"Host: {authority}",
            "User-Agent: honkdb-python",
            "Accept-Encoding: identity",
            f"Honk-Request-Check: {check}",
        ]
        if self.body is not None:
            lines += [f"Content-Type: {self.content_type}", f"Content-Length: {len(self.body)}"]
        if self.file_name is not None:
            lines.append(f"Honk-File-Name: {self.file_name}")
        if self.expected_file is not None:
            lines.append(f"Honk-File-Expected: {self.expected_file}")
        return ("\r\n".join(lines) + "\r\n").encode("ascii")


# Requests


def query(
    text: str, params: Mapping[str, Any] | None, max_rows: int | None, zone: str | None
) -> Request[Result]:
    body = _query("query", text, params, zone)
    if max_rows is not None:
        body["max_rows"] = whole(max_rows, "max_rows", least=0)
    return Request("query", "POST", "/v1/query", _decode.result, _json_body("query", body))


def _query(
    operation: str, text: str, params: Mapping[str, Any] | None, zone: str | None
) -> dict[str, Any]:
    if not isinstance(text, str):
        raise ConfigError(operation=operation, detail="the query must be a text")
    body: dict[str, Any] = {"query": exact(text)}
    if params is not None:
        body["params"] = _params(operation, params)
    if zone is not None:
        body["zone"] = zone
    return body


def _rows(answer: Answer) -> _export.Rows:
    # ``Call`` makes this kind of answer for an export.
    assert isinstance(answer, _export.ExportAnswer)
    return _export.Rows(answer)


def export(
    text: str, params: Mapping[str, Any] | None, zone: str | None
) -> Request[_export.Rows]:
    body = _json_body("export", _query("export", text, params, zone))
    return Request("export", "POST", "/v1/export", _rows, body, is_export=True)


def schema() -> Request[Schema]:
    return Request("schema", "GET", "/v1/schema", _decode.schema)


def _params(operation: str, params: Mapping[str, Any]) -> dict[str, Any]:
    pairs = _pairs(params) if isinstance(params, Mapping) else [(None, None)]
    are_names = all(isinstance(name, str) and _NAME.fullmatch(name) for name, _ in pairs)
    if not are_names or len(dict(pairs)) != len(pairs):
        raise ConfigError(
            operation=operation, detail="params must be a dictionary with the names, without the $"
        )
    body: dict[str, Any] = {}
    for name, value in pairs:
        is_list = isinstance(value, list | tuple | set | frozenset)
        found = [_param(operation, one) for one in (value if is_list else [value])]
        if None in found:
            # The value stays out of the text. The name is from the program, not from its user.
            raise ConfigError(
                operation=operation,
                detail=f"the value of ${name} has no type of HonkDB. A datetime needs a time "
                "zone, a number must be finite, a link has no sign and no zeros before it, and a "
                "list has no lists in it",
            )
        values = [one[0] for one in found if one]
        body[name] = values if is_list else values[0]
    return body


def _param(operation: str, value: object) -> tuple[object] | None:
    """Returns the JSON form of one value in a tuple, or ``None``."""
    kind = None
    is_param = isinstance(value, Param)
    if isinstance(value, Param):
        kind, value = exact(value.type), value.value
    try:
        value = exact(value)
    except TypeError:
        return None
    if is_param:
        if not isinstance(kind, str) or not PARAM_TYPE.fullmatch(kind):
            raise ConfigError(
                operation=operation,
                detail="the type of a Param is one of an answer, such as 'decimal', 'money EUR' or "
                "'link customers', but not 'file' or 'json'",
            )
        if not isinstance(value, str | int | float | Decimal | None):
            return None
        if kind == "decimal" or kind.startswith(("money ", "link ")):
            # The server takes no JSON number here, because it could lose digits.
            if isinstance(value, float | bool):
                return None
            if isinstance(value, int):
                value = str(value)
            if kind.startswith("link ") and value is not None and not _is_id(value):
                return None
    elif value is None or isinstance(value, str | bool | int):
        return (value,)
    elif isinstance(value, float):
        kind = "float"
    elif isinstance(value, Decimal):
        kind = "decimal"
    elif isinstance(value, datetime.datetime):
        kind = "timestamp"
    elif isinstance(value, datetime.date):
        kind = "date"
    else:
        return None
    try:
        plain = value if isinstance(value, str | int | float | None) else _plain(value)
    except (TypeError, OverflowError):
        return None
    if isinstance(plain, float) and not math.isfinite(plain):
        return None
    return ({"type": kind, "value": plain},)


def write(
    changes: Sequence[Mapping[str, Any]], reason: str | None, operation: str = "write"
) -> Request[WriteResult]:
    body = _changes(operation, changes, reason)
    return Request(
        operation,
        "POST",
        "/v1/write",
        functools.partial(_decode.write, sent=_operations(body)),
        _json_body(operation, body),
        changes_data=True,
        can_retry=False,
        takes_key=True,
    )


def dry_run(changes: Sequence[Mapping[str, Any]]) -> Request[DryRunResult]:
    body = _changes("dry_run", changes, None) | {"dry_run": True}
    return Request(
        "dry_run",
        "POST",
        "/v1/write",
        functools.partial(_decode.dry_run, sent=_operations(body)),
        _json_body("dry_run", body),
        # It saves nothing, but it goes to the address for writes. Only a read is sent again.
        can_retry=False,
    )


def load(
    changes: Sequence[Mapping[str, Any]],
    create: Mapping[str, Any] | Missing,
    reason: str | None,
) -> Request[LoadResult]:
    head = {} if reason is None else {"reason": reason}
    sent, labels, body = _load("load", changes, create, head)
    return Request(
        "load",
        "POST",
        "/v1/load",
        functools.partial(_decode.loaded, sent=sent, labels=labels),
        body,
        content_type="application/x-ndjson",
        changes_data=True,
        can_retry=False,
        takes_key=True,
        is_file=True,
    )


def dry_run_load(
    changes: Sequence[Mapping[str, Any]], create: Mapping[str, Any] | Missing
) -> Request[LoadDryRun]:
    sent, _, body = _load("dry_run_load", changes, create, {"dry_run": True})
    return Request(
        "dry_run_load",
        "POST",
        "/v1/load",
        functools.partial(_decode.tried_load, sent=sent),
        body,
        content_type="application/x-ndjson",
        can_retry=False,
        is_file=True,
    )


def _load(
    operation: str,
    changes: Sequence[Mapping[str, Any]],
    create: Mapping[str, Any] | Missing,
    head: dict[str, Any],
) -> tuple[tuple[str, ...], frozenset[str], bytes]:
    """Returns the operations, the labels and the bytes of a load. Each change is one line."""
    head = _copy(operation, head)
    if create is not Missing.MISSING:
        made = _copy(operation, create)
        if not isinstance(made, dict) or not made:
            # Without it, the changes would go to a collection that already exists.
            raise ConfigError(
                operation=operation,
                detail="create must be a dictionary with the new collection. For a load without "
                "one, leave it out",
            )
        if (problem := _problem_of_names(made)) is not None:
            raise ConfigError(operation=operation, detail=f"in create, {problem}")
        head["create"] = made
    body = _changes(operation, changes, None)
    lines = []
    size = 0
    for line in [head, *body["changes"]]:
        # JSON has no line feed outside of a text, and in a text it is written as \\n.
        lines.append(_dumped(operation, line))
        if len(lines[-1]) > MAX_REQUEST:
            detail = f"line {len(lines)} is too long. A line of a load can have 4 MiB"
            raise ConfigError("too_large", operation=operation, detail=detail)
        size += len(lines[-1]) + 1
        if size > MAX_LOAD:
            detail = "a load can have at most 256 MiB, and often less: see load_bytes of info()"
            raise ConfigError("too_large", operation=operation, detail=detail)
    lines.append(b"")
    labels = frozenset(
        change["ref"] for change in body["changes"] if isinstance(change, dict) and "ref" in change
    )
    return _operations(body), labels, b"\n".join(lines)


def remember(
    topic: str, text: str, more: dict[str, Any], reason: str | None
) -> Request[SavedNote]:
    given = _given("remember", more)
    problem = _problem_of_note(given)
    if problem is not None:
        raise ConfigError(operation="remember", detail=problem)
    change = {"op": "remember", "topic": topic, "text": text} | given
    # It never has a key, because a repeated answer has no notes.
    return Request(
        "remember",
        "POST",
        "/v1/write",
        _decode.remembered,
        write([change], reason, "remember").body,
        changes_data=True,
        can_retry=False,
    )


def _given(operation: str, options: dict[str, Any]) -> dict[str, Any]:
    """Returns a copy of the options that the caller gave."""
    given = {name: value for name, value in options.items() if value is not Missing.MISSING}
    vector = given.get("vector")
    if isinstance(vector, Vector):
        given["vector"] = {"model": vector.model, "values": vector.values}
    elif vector is not None:
        raise ConfigError(operation=operation, detail="vector must be a Vector")
    return _copy(operation, given)


def forget(id: int, version: int, reason: str | None) -> Request[None]:
    if not _is_version(version):
        raise ConfigError(operation="forget", detail=_WRONG_VERSION)
    place = {"id": whole(id, "id"), "version": version}
    return Request(
        "forget",
        "POST",
        "/v1/write",
        _decode.forgotten,
        write([{"op": "forget", **place}], reason, "forget").body,
        changes_data=True,
        can_retry=False,
        takes_key=True,
    )


def recall(filters: dict[str, Any]) -> Request[RecallResult]:
    given = _given("recall", filters)
    for name, value in given.items():
        if value is None or _is_blank(value):
            # Without the filter, the program would get other notes than it wanted.
            raise ConfigError(
                operation="recall",
                detail=f"{name} must not be None or blank. To search without it, leave it out",
            )
    if "vector" in given and not _is_vector(given["vector"]):
        raise ConfigError(operation="recall", detail=_WRONG_VECTOR)
    if not _is_id_of_note(given.get("record", 1)):
        raise ConfigError(operation="recall", detail=_WRONG_RECORD)
    ids = given.get("ids", [1])
    if not isinstance(ids, list) or not ids or not all(map(_is_id_of_note, ids)):
        raise ConfigError(operation="recall", detail=_WRONG_IDS)
    body = _json_body("recall", given)
    return Request("recall", "POST", "/v1/recall", _decode.recalled, body)


def content(ask: str, members: Mapping[str, Any] | None) -> Request[ContentResult]:
    """Asks about the content of a website. The server knows which members each question has."""
    if members is not None and not isinstance(members, dict):
        raise ConfigError(operation="content", detail="the members must be a dictionary")
    copy: dict[str, Any] = _copy("content", {"ask": ask, "members": members or {}})
    ask, wanted = copy["ask"], copy["members"]
    if not isinstance(ask, str) or _is_blank(ask):
        raise ConfigError(
            operation="content",
            detail="the first argument must be the question as a text, such as 'pages'",
        )
    if "ask" in wanted:
        raise ConfigError(
            operation="content", detail="the question is the first argument, and not a member"
        )
    for value in wanted.values():
        if value is None or _is_blank(value) or value == []:
            # Without the member, the answer would have more documents than the program wanted.
            raise ConfigError(
                operation="content",
                detail="a member must not be None, blank or an empty list. To ask without it, "
                "leave it out",
            )
    body = checked_size("content", _dumped("content", {"ask": ask, **wanted}))
    return Request("content", "POST", "/v1/content", _decode.content, body)


def try_pattern(
    pattern: str, values: Sequence[str], collection: str | Missing, field: str | Missing
) -> Request[PatternResult]:
    problem = None
    texts = [exact(one) for one in values] if isinstance(values, list | tuple) else None
    if not isinstance(pattern, str):
        problem = "the pattern must be a text"
    elif texts is None or not all(isinstance(one, str) for one in texts):
        problem = "values must be a list of texts"
    column = {"collection": exact(collection), "field": exact(field)}
    names = column.values()
    has_field = any(one is not Missing.MISSING for one in names)
    if has_field and not all(isinstance(one, str) and not _is_blank(one) for one in names):
        # Without the field, the program would believe that its values fit.
        problem = "give the names of the collection and of the field, or none of them"
    if problem is not None or texts is None:
        raise ConfigError(operation="try_pattern", detail=problem)
    body = {"pattern": exact(pattern), "values": texts} | ({"column": column} if has_field else {})
    decode = functools.partial(_decode.tried_pattern, count=len(texts), has_field=has_field)
    return Request(
        "try_pattern", "POST", "/v1/pattern", decode, _json_body("try_pattern", body)
    )


def history(
    collection: str | None,
    id: int | None,
    change: int | None,
    before: int | None,
    limit: int | None,
) -> Request[HistoryPage]:
    is_record = collection is not None and id is not None
    kinds = [is_record, change is not None, before is not None]
    if (collection is None) != (id is None) or sum(kinds) > 1:
        raise ConfigError(
            operation="history", detail="give collection and id, or change, or before, or none"
        )
    body: dict[str, Any] = {}
    if collection is not None:
        body["collection"] = collection = exact(collection)
    numbers = {"id": id, "change": change, "before": before, "limit": limit}
    for name, value in numbers.items():
        if value is not None:
            body[name] = whole(value, name, least=0 if name == "id" else 1)
    return Request(
        "history",
        "POST",
        "/v1/history",
        functools.partial(_decode.history, collection=collection),
        _json_body("history", body),
    )


def upload_file(
    collection: str,
    id: int,
    field: str,
    name: str,
    content: bytes,
    media_type: str | None,
    expected: str | NoFile | Missing = Missing.MISSING,
) -> Request[int | None]:
    data, size = None, 0
    if isinstance(content, bytes | bytearray | memoryview):
        try:
            # The buffer has the bytes and their true number. A file that is too large is not
            # copied.
            with memoryview(content) as view:
                size = view.nbytes
                data = bytes(view) if size <= MAX_FILE else b""
        except (TypeError, ValueError, BufferError):
            pass
    if data is None:
        raise ConfigError(operation="upload_file", detail="the content must be bytes")
    if max(size, len(data)) > MAX_FILE:
        raise ConfigError("too_large", operation="upload_file", detail="a file can have 25 MiB")
    if media_type is None:
        # Then the server looks at the ending of the name.
        media_type = "application/octet-stream"
    elif not isinstance(media_type, str) or not _MEDIA_TYPE.fullmatch(media_type):
        raise ConfigError(operation="upload_file", detail="the media type is not valid")
    name = exact(name)
    coded = _encoded(name)
    if coded is None or len(name.encode("utf-8")) > 255 or _is_bad_file_name(name):
        # The name stays out of the text, because it can be private.
        raise ConfigError(
            operation="upload_file",
            detail="the name of a file has 1 to 255 bytes, without /, \\, : and control "
            "characters, and not only points and spaces",
        )
    target = _file_target("upload_file", {"collection": collection, "id": id, "field": field})
    expected = exact(expected)
    if isinstance(expected, str) and _HASH.fullmatch(expected):
        # The hash is as private as the file, and a proxy writes addresses to its log.
        target += "&expected=sha256"
    elif expected is NoFile.NO_FILE:
        target += "&expected=null"
    elif expected is not Missing.MISSING:
        raise ConfigError(
            operation="upload_file",
            detail="expected must be NO_FILE, or a SHA-256 with 64 of the characters 0-9 and a-f. "
            "For an upload that compares nothing, leave expected out",
        )
    return Request(
        "upload_file",
        "PUT",
        target,
        _decode.upload,
        data,
        content_type=exact(media_type),
        file_name=coded,
        expected_file=expected if isinstance(expected, str) else None,
        changes_data=True,
        can_retry=False,
        is_file=True,
    )


def _is_bad_file_name(name: str) -> bool:
    return not name.strip(". ") or any(one in name for one in "/\\:")


def download_file(collection: str, id: int, field: str) -> Request[Download]:
    parts = {"collection": collection, "id": id, "field": field}
    return Request(
        "download_file",
        "GET",
        _file_target("download_file", parts),
        _decode.download,
        is_file=True,
        max_answer=MAX_FILE,
    )


def key_time(operation: str) -> Request[int | None]:
    """Asks for how many seconds the server knows a key. It is a part of a write."""
    return Request(operation, "GET", "/v1/info", _decode.key_time)


def info() -> Request[ServerInfo]:
    return Request("info", "GET", "/v1/info", _decode.info)


def describe() -> Request[str]:
    return Request("describe", "GET", "/v1/describe", _decode.text)


def backup() -> Request[BackupResult]:
    # A second backup would take the disk space of the first one again.
    return Request(
        "backup",
        "POST",
        "/v1/backup",
        _decode.backup,
        b"",
        changes_data=True,
        can_retry=False,
        is_file=True,
    )


def is_up(operation: str) -> Request[bool]:
    path = {"health": "/healthz", "ready": "/readyz"}[operation]
    # These need no token, so they do not get one.
    return Request(operation, "GET", path, lambda _: True, has_token=False, is_look=True)


def whole(value: object, name: str, least: int = 1) -> int:
    if type(value) is not int or not least <= value <= MAX_ID:
        raise ConfigError(detail=f"{name} must be a whole number from {least} to 2^63-1")
    return value


def exact(value: T) -> T:
    """Returns a value as one of the exact type of Python, when its class is made from this type.

    The checks and the request use this copy, so the server gets the checked value.
    """
    found: object = value
    if isinstance(value, str):
        found = str.__str__(value)
    elif isinstance(value, int) and not isinstance(value, bool):
        found = int.__int__(value)
    elif isinstance(value, float):
        found = float.__float__(value)
    elif isinstance(value, Decimal):
        found = Decimal(value)
    elif isinstance(value, datetime.datetime):
        # This asks the time zone one time. The copy has the offset and not the zone.
        found = _date(value, datetime.datetime)
    elif isinstance(value, datetime.date):
        found = _date(value, datetime.date)
    return cast(T, found)


def _date(value: datetime.date, kind: type[datetime.date]) -> datetime.date:
    """Copies a date or a time, and refuses one that has more than its copy, as nanoseconds."""
    text = kind.isoformat(value)
    copy = kind.fromisoformat(text)
    if type(value) is not kind:
        # The own text is only for this comparison. The request always gets the copy.
        own: object = value.isoformat()
        if not isinstance(own, str) or (str.__str__(own) != text and not _is_same(own, copy)):
            raise ConfigError(
                detail="a date or a time has more in its own text than the client can send, such "
                "as nanoseconds. Round it to microseconds, or give it as a text"
            )
    return copy


def _is_same(text: str, copy: datetime.date) -> bool:
    """Does another form of the text, such as one with more zeros, have the value of the copy?"""
    text = _ZEROS.sub(r"\1", text)
    if _FINER.search(text):
        # Python would drop these digits without an error.
        return False
    try:
        return type(copy).fromisoformat(text) == copy
    except ValueError:
        return False


def _pairs(value: Mapping[Any, Any]) -> list[tuple[Any, Any]]:
    """Reads a dictionary one time."""
    return [(exact(name), part) for name, part in value.items()]


def _is_id(value: object) -> bool:
    """Is this the id of a record, as a number or as a text without a sign and zeros before it?"""
    if isinstance(value, str) and _ID.fullmatch(value):
        value = int(value)
    return type(value) is int and 0 <= value <= MAX_ID


def _has_wrong_id(change: object) -> bool:
    if not isinstance(change, dict):
        return False
    # The server says what is wrong with an operation that is not known here.
    place = change.get("record") if change.get("op") == "insert" else change
    id = place.get("id") if isinstance(place, dict) else None
    return id is not None and not _is_id(id)


# For these, ``expected`` is the version that visitors see, or the hash of a type, and not a record.
_NO_RECORD = (
    *("publish", "go_back", "set_type", "delete_type", "set_settings", "delete_settings"),
)


def _has_wrong_expected(change: object) -> bool:
    """Is there an ``expected`` without a field? Without the member, a write compares nothing."""
    if not isinstance(change, dict) or "expected" not in change:
        return False
    if change.get("op") in _NO_RECORD:
        return False
    expected = change["expected"]
    return not isinstance(expected, dict) or not expected


_WRONG_VERSION = (
    "version must be the number that recall gave. Read the note again with recall"
)
_WRONG_REPLACES = "replaces must be the version that recall gave. Read the note again with recall"
_WRONG_LINKS = "links must be a list with the ids of notes"
_WRONG_CITES = "cites must be a list with the names of records, such as 'orders/17'"
_WRONG_IDS = (
    "ids must be a list with the id of at least one note. To search in all notes, leave it out"
)
_WRONG_RECORD = "record must be the id of a record"
_WRONG_VECTOR = "vector must have the name of a model, and a list with at least one finite number"


# Without one of these, the note is another one: for more readers, or for a longer time.
_OPTIONS_OF_NOTE = (
    *("also", "about", "record", "space", "source"),
    *("pinned", "until", "links", "cites", "vector"),
)


def _is_blank(value: object) -> bool:
    """The server reads a blank text as left out. ``strip`` removes all that the server does."""
    return isinstance(value, str) and not str.strip(value)


def _problem_of_note(note: dict[str, Any]) -> str | None:
    for name in _OPTIONS_OF_NOTE:
        if name in note and (note[name] is None or _is_blank(note[name])):
            return f"{name} must not be None or blank. For a note without it, leave it out"
    links = note.get("links", [])
    if not isinstance(links, list) or not all(map(_is_id_of_note, links)):
        return _WRONG_LINKS
    if not _is_id_of_note(note.get("record", 1)):
        return _WRONG_RECORD
    cites = note.get("cites", [])
    if not isinstance(cites, list) or not all(isinstance(one, str) for one in cites):
        return _WRONG_CITES
    if any(map(_is_blank, cites)):
        return _WRONG_CITES
    if "vector" in note and not _is_vector(note["vector"]):
        return _WRONG_VECTOR
    return None if _is_version(note.get("replaces", 1)) else _WRONG_REPLACES


def _is_id_of_note(value: object) -> bool:
    return _is_id(value) and value not in (0, "0")


def _is_vector(value: object) -> bool:
    """Looks at the form of a vector in JSON. The server knows how many numbers it can have."""
    if not isinstance(value, dict) or value.keys() != {"model", "values"}:
        return False
    model, values = value["model"], value["values"]
    if not isinstance(model, str) or _is_blank(model) or not isinstance(values, list):
        return False
    return bool(values) and all(
        type(one) is int or (type(one) is float and math.isfinite(one)) for one in values
    )


def _is_version(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_ID


def _problem_of(change: object) -> str | None:
    """Looks for a value that the program lost, where the server would do more without it."""
    if not isinstance(change, dict):
        return None
    if change.get("op") == "forget" and not _is_version(change.get("version")):
        return _WRONG_VERSION
    if change.get("op") == "remember":
        return _problem_of_note(change)
    if change.get("op") == "insert" and "ref" in change:
        # Without its label, no other change could have a link to the record.
        is_label = isinstance(change["ref"], str) and not _is_blank(change["ref"])
        return None if is_label else "ref must be a text that is not empty"
    if change.get("op") != "add_fields":
        return None
    if change.get("fields") == []:
        return "fields must have at least one field"
    fill = change.get("fill")
    if "fill" in change and (not isinstance(fill, dict) or not fill or None in fill.values()):
        return (
            "fill must be a dictionary with at least one field, and no value can be None. To fill "
            "nothing, leave fill out"
        )
    return None


def _problem_of_names(change: object) -> str | None:
    """Looks at ``reuse_names``, in each operation."""
    if not isinstance(change, dict) or "reuse_names" not in change:
        return None
    names = change["reuse_names"]
    if isinstance(names, list) and names and all(isinstance(name, str) for name in names):
        return None
    return "reuse_names must be a list with at least one name. To use no name again, leave it out"


def _operations(body: dict[str, Any]) -> tuple[str, ...]:
    """The names of the operations. They tell which members the answer must have."""
    names = [one.get("op") for one in body["changes"] if isinstance(one, dict)]
    return tuple(name for name in names if isinstance(name, str))


def _changes(
    operation: str, changes: Sequence[Mapping[str, Any]], reason: str | None
) -> dict[str, Any]:
    if isinstance(changes, Mapping | str | bytes) or not isinstance(changes, Sequence):
        raise ConfigError(operation=operation, detail="changes must be a list of dictionaries")
    copy = _copy(operation, list(changes))
    for position, change in enumerate(copy, 1):
        if _has_wrong_expected(change):
            raise ConfigError(
                operation=operation,
                detail=f"expected in change {position} must be a dictionary with at least one "
                "field. For a write that compares nothing, leave expected out",
            )
        problem = _problem_of(change) or _problem_of_names(change)
        if problem is not None:
            raise ConfigError(operation=operation, detail=f"in change {position}, {problem}")
    if any(_has_wrong_id(change) for change in copy):
        raise ConfigError(
            operation=operation,
            detail="an id must be a whole number from 0 to 2^63-1, as a number or as a text "
            "without a sign and without zeros before it",
        )
    body: dict[str, Any] = {"changes": copy}
    if reason is not None:
        body["reason"] = reason
    return body


def _file_target(operation: str, parts: Mapping[str, object]) -> str:
    encoded = []
    for name, value in parts.items():
        text = str(whole(value, "id")) if name == "id" else _encoded(value)
        if text is None:
            # The value stays out of the text: it can be the name of a private file.
            raise ConfigError(
                operation=operation,
                detail=f"{name} must be a text of 1 to 1024 characters, without control characters",
            )
        encoded.append(f"{name}={text}")
    return "/v1/file?" + "&".join(encoded)


def _encoded(value: object) -> str | None:
    value = exact(value)
    if not isinstance(value, str) or not 0 < len(value) <= 1024 or _CONTROL.search(value):
        return None
    try:
        return quote(value, safe="")
    except UnicodeEncodeError:
        return None


def _plain(value: object) -> object:
    """Changes a Python value to one that JSON has."""
    if isinstance(value, Decimal):
        # As a text, all digits arrive. A JSON number would lose some.
        if value.is_finite():
            return format(value, "f")
    elif isinstance(value, datetime.datetime):
        if value.utcoffset() is not None:
            return value.astimezone(datetime.UTC).replace(tzinfo=None).isoformat() + "Z"
    elif isinstance(value, datetime.date):
        return value.isoformat()
    raise TypeError


def _copied(value: object) -> object:
    """Returns a copy with only exact types of Python. It reads each part of the value one time."""
    if isinstance(value, Ref):
        return {"ref": exact(value.label)}
    if isinstance(value, list | tuple):
        return [_copied(part) for part in value]
    if isinstance(value, dict):
        pairs = _pairs(value)
        copy = {name: _copied(part) for name, part in pairs}
        # ``json`` would write 1 and "1" as the same name. Each name has one value.
        if len(copy) != len(pairs) or not all(isinstance(name, str) for name in copy):
            raise TypeError
        return copy
    return exact(value)


def _copy(operation: str, value: T) -> T:
    found = None
    try:
        found = (cast(T, _copied(value)),)
    except (TypeError, ValueError, RecursionError):
        # These errors can show the value, so they go away here.
        pass
    if found is None:
        raise _no_form(operation)
    return found[0]


def _no_form(operation: str) -> ConfigError:
    return ConfigError(
        operation=operation,
        detail="a value has no form in JSON. A datetime needs a time zone, a number must be "
        "finite, and each name in a dictionary must be a text",
    )


def _json_body(operation: str, body: Mapping[str, Any]) -> bytes:
    return checked_size(operation, _dumped(operation, _copy(operation, body)))


def _dumped(operation: str, copy: Mapping[str, Any]) -> bytes:
    """Writes a value that ``_copy`` returned."""
    data = None
    try:
        text = json.dumps(
            copy, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=_plain
        )
        data = text.encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        # These errors can show the value, so they go away here.
        pass
    if data is None:
        raise _no_form(operation)
    return data


def checked_size(operation: str, data: bytes) -> bytes:
    if len(data) > MAX_REQUEST:
        raise ConfigError("too_large", operation=operation, detail="a request can have 4 MiB")
    return data


# Answers
