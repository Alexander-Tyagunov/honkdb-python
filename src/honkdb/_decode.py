"""Makes values from the bytes of an answer. It believes nothing that the server sends."""

from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Callable, Generator, Iterator
from decimal import Decimal
from itertools import accumulate
from typing import Any, TypeVar, cast

from ._http import Answer
from ._model import (
    AddedField,
    BackupResult,
    ContentResult,
    Download,
    DryRunResult,
    HistoryPage,
    LoadDryRun,
    LoadResult,
    Note,
    PatternColumn,
    PatternExample,
    PatternFit,
    PatternPart,
    PatternResult,
    ProtocolError,
    RecallResult,
    RecallStep,
    Renamed,
    Result,
    SavedNote,
    Schema,
    SchemaCaller,
    SchemaCheck,
    SchemaCollection,
    SchemaComputed,
    SchemaField,
    SchemaHistory,
    SecondLink,
    ServerInfo,
    ServerMessage,
    Stats,
    UnknownOutcomeError,
    WriteResult,
    inner,
    too_large,
)

T = TypeVar("T")
Types = dict[str, dict[str, str]]
Place = tuple[str | int, ...]
# Gets a whole answer and a place in it. Is there a value that is as the user wrote it?
IsFree = Callable[[Any, Place], bool]

_INT = re.compile(r"-?[0-9]{1,19}", re.ASCII)
_ID = re.compile(r"0|[1-9][0-9]{0,18}", re.ASCII)
_DECIMAL = re.compile(r"-?[0-9]{1,40}(?:\.[0-9]{1,40})?", re.ASCII)
_HASH = re.compile(r"[0-9a-f]{64}")
_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_STATES = ("before", "after", "record")
# The members that a write and a dry run have.
_BOTH = (
    *("types", "triggers", "added_fields", "second_links"),
    *("renamed", "schema_kept", "notes", "content"),
)
_ONLY_WRITE = ("defaults", "defaults_complete", "note")
_RENAMES = {"rename_field", "rename_collection"}
_ONLY_DRY_RUN = ("roles_changed", "outside", "older_versions", "reuse_risk")
# The members that each note has, and those that some have.
_NOTE = ("topic", "text", "by", "role", "created", "updated")
_MORE = ("also", "about", "space", "source", "until")
_NOTE_PARTS = ("id", "version", "pinned", "links", "record", "cites")
_LOAD = ("inserted", "updated", "deleted")
# Each of these changes of the content of a website has one result in the answer.
_OF_CONTENT = frozenset(
    "set_type delete_type add_document move_document delete_document restore_document add_blocks "
    "set_block move_block delete_block publish go_back erase_version set_settings "
    "delete_settings".split()
)
_COLLECTION = (
    *("name", "access", "memory", "is_filtered", "count"),
    *("fields", "computed", "checks", "unique_together"),
)
_FIELD = (
    *("name", "type", "choices", "indexed", "required", "unique"),
    *("default", "default_expression", "auto"),
)
# The most that HonkDB sends: a JSON value can have 127 levels, and 4 more are around it.
MAX_DEPTH = 131
# The check of an answer has steps of this size. Between them, the call looks at its time limit.
_STEP = 1 << 16
_UNUSED = bytes(byte for byte in range(256) if byte not in b'",[]{}')
# As signed bytes: 1 for a list or object that begins, and -1 for one that ends.
_LEVELS = bytes.maketrans(b"[{]}", b"\x01\x01\xff\xff")
# Almost all answers have fewer levels.
_USUAL_DEPTH = 8
# The server cuts long values in its errors, so an error of HonkDB is much shorter.
_MAX_ERROR = 256 << 10
# HonkDB has no longer number, and Python needs very much time to read one.
_MAX_DIGITS = 1000
_MAX_STEPS = 10_000


def _wrong(code: str | None = None, *, detail: str) -> ProtocolError:
    return inner(ProtocolError(code, detail=detail))


def _steps(data: bytes, max_values: int) -> Generator[None, None, str | None]:
    """Looks at JSON before the parser does. Returns the name of a problem, or ``None``.

    Very small values need far more memory than their text, so their number has a limit. Each list
    and object counts as four values. The parser finds a list that ends as an object.

    A server can send any bytes, so the time and the memory must grow evenly with their number.
    Thus a step counts before it keeps anything, and it keeps only the brackets outside of texts.
    """
    if b"\\" in data:
        data = data.replace(b"\\\\", b"").replace(b'\\"', b"")
    max_containers = max(max_values // 4, 1)
    commas = begins = ends = 0
    brackets = bytearray()
    # The quote of a text that goes on in the next step.
    quote = b""
    for at in range(0, len(data), _STEP):
        if at:
            yield
        # Most texts are two quotes now. The others have a needed byte between their quotes.
        part = (quote + data[at : at + _STEP].translate(None, _UNUSED)).replace(b'""', b"")
        quote = b""
        if b'"' in part:
            if part.count(b'"') % 2:
                quote = b'"'
                part = part[: part.rindex(quote)]
            part = re.sub(rb'"[^"]*"', b"", part)
        commas += part.count(b",")
        if commas >= max_values:
            return "values"
        begins += part.count(b"[") + part.count(b"{")
        if begins > max_containers:
            return "containers"
        ends += part.count(b"]") + part.count(b"}")
        if ends > begins:
            return "form"
        brackets += part.translate(_LEVELS, b",")
    if quote or begins != ends:
        return "form"
    return (yield from _depth_steps(bytes(brackets)))


def _depth_steps(data: bytes) -> Generator[None, None, str | None]:
    """Looks at the levels. ``data`` has only the bytes of ``_LEVELS``."""
    # This is the fast way for usual answers. Each round removes the innermost level.
    for _ in range(_USUAL_DEPTH):
        data = data.replace(b"\x01\xff", b"")
        if not data:
            return None
    level = deepest = 0
    for at in range(0, len(data), _STEP):
        if at:
            yield
        levels = list(accumulate(memoryview(data)[at : at + _STEP].cast("b"), initial=level))
        if min(levels) < 0:
            return "form"
        level, deepest = levels[-1], max(deepest, max(levels))
    return "depth" if deepest + _USUAL_DEPTH > MAX_DEPTH else None


def problem_of(data: bytes, max_values: int) -> str | None:
    """Does all steps at once."""
    steps = _steps(data, max_values)
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return cast(str | None, end.value)


def _refuse(_: str) -> Any:
    raise ValueError


def _whole(text: str) -> int:
    if len(text.lstrip("-")) > _MAX_DIGITS:
        raise ValueError
    return int(text)


class _Repeated(dict[str, Any]):
    """An object that had the same name two times. The parser keeps only the last value."""


def _has_repeat(value: Any, place: Place, is_free: Callable[[Place], bool]) -> bool:
    if type(value) is _Repeated and not is_free(place):
        return True
    parts = value.items() if isinstance(value, dict) else enumerate(value)
    inner_ones = [(at, part) for at, part in parts if isinstance(part, list | dict)]
    if not inner_ones or is_free(place):
        return False
    return any(_has_repeat(part, (*place, at), is_free) for at, part in inner_ones)


def _nothing(_value: Any, _place: Place) -> bool:
    return False


def read_json(data: bytes, max_values: int, is_free: IsFree = _nothing) -> Any:
    return _parse(data, max_values, problem_of(data, max_values), is_free)


def _parse(data: bytes, max_values: int, problem: str | None, is_free: IsFree) -> Any:
    """Reads JSON. A number with a fraction becomes a ``Decimal``, which has all its digits.

    A name can be in an object only once, except where ``is_free(value, place)`` is true.
    """
    is_repeated = False

    def new_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal is_repeated
        value = dict(pairs)
        if len(value) == len(pairs):
            return value
        is_repeated = True
        return _Repeated(value)

    if problem is None:
        try:
            value = json.loads(
                data.decode("utf-8"),
                parse_float=Decimal,
                parse_int=_whole,
                parse_constant=_refuse,
                object_pairs_hook=new_object,
            )
        except (ValueError, ArithmeticError, RecursionError):
            problem = "form"
    if problem is None:
        if is_repeated and _has_repeat(value, (), lambda place: is_free(value, place)):
            raise _wrong("repeated_name", detail="an object has the same name two times")
        return value
    if problem == "values":
        advice = "Ask for fewer rows, fields or entries, or give the client a larger max_values"
        raise too_large("values", max_values, advice)
    if problem == "containers":
        advice = "Ask for fewer rows or entries, or give the client a larger max_values"
        raise too_large("lists and objects", max(max_values // 4, 1), advice)
    if problem == "depth":
        raise _wrong(detail=f"the answer has more than {MAX_DEPTH} levels of lists and objects")
    raise _wrong(detail="the answer is not valid JSON")


def _is_json(answer: Answer) -> bool:
    kind = answer.headers.get(b"content-type", b"").split(b";")[0].strip().lower()
    return kind == b"application/json" and (answer.status == 200 or answer.size <= _MAX_ERROR)


def check(answer: Answer) -> Iterator[None]:
    """Looks at the JSON of an answer in steps. A short answer has only one, without a stop."""
    if _is_json(answer):
        answer.problem = yield from _steps(answer.body, answer.max_values)


def _object(answer: Answer, is_free: IsFree = _nothing) -> dict[str, Any]:
    """Reads the object of an answer. ``is_free`` finds the values of the user."""
    value = None
    if _is_json(answer):
        value = _parse(answer.body, answer.max_values, answer.problem, is_free)
        answer.check_time()
    if type(value) is not dict:
        raise _wrong(detail="the answer is not a JSON object")
    return value


def _get(source: dict[str, Any], name: str, kind: type[T], default: T | None = None) -> T:
    value = source.get(name, default)
    if type(value) is not kind:
        raise _wrong(detail=f"the answer has no valid '{name}'")
    return value


def _list_of(source: dict[str, Any], name: str, kind: type[T], default: Any = None) -> list[T]:
    values = _get(source, name, list, default)
    if any(type(value) is not kind for value in values):
        raise _wrong(detail=f"the answer has no valid '{name}'")
    return values


def _others(source: dict[str, Any], *known: str) -> dict[str, Any]:
    """Returns the members that this version does not read. No error may have a part of them."""
    return {name: value for name, value in source.items() if name not in known}


# A value of the type json is as the user wrote it, so a name can be there two times. The two
# functions get a place in an answer, and tell if this value has that type.


def _is_json_in_row(body: Any, place: Place) -> bool:
    if len(place) != 3 or place[0] != "rows":
        return False
    types, column = body.get("types"), place[2]
    is_known = type(types) is list and type(column) is int and column < len(types)
    return is_known and types[column] == "json"


def _is_json_in_record(body: Any, place: Place, collection: str | None = None) -> bool:
    if len(place) != 4 or place[0] not in ("defaults", "records", "states", "changes"):
        return False
    entry, types = body[place[0]][place[1]], body.get("types")
    if place[2] not in _STATES or not isinstance(entry, dict) or not isinstance(types, dict):
        return False
    name = entry.get("collection", collection)
    fields = types.get(name) if type(name) is str else None
    return isinstance(fields, dict) and fields.get(place[3]) == "json"


def columns_of(body: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Returns the names of the columns and their types."""
    columns, types = _list_of(body, "columns", str), _list_of(body, "types", str)
    if len(columns) != len(types):
        raise _wrong(detail="the types do not fit the columns")
    return tuple(columns), tuple(types)


def result(answer: Answer) -> Result:
    body = _object(answer, _is_json_in_row)
    columns, types = columns_of(body)
    rows = _list_of(body, "rows", list)
    if any(len(row) != len(columns) for row in rows):
        raise _wrong(detail="the rows do not fit the columns")
    for at, kind in enumerate(types):
        convert = converter(kind)
        if convert is not None:
            convert_column(rows, at, convert)
            answer.check_time()
    source = _get(body, "stats", dict)
    stats = Stats(
        rows=_get(source, "rows", int),
        truncated=_get(source, "truncated", bool),
        plan=_get(source, "plan", str) if "plan" in source else None,
        scanned=_get(source, "scanned", int) if "scanned" in source else None,
        elapsed_us=_get(source, "elapsed_us", int) if "elapsed_us" in source else None,
        other=_others(source, "rows", "truncated", "plan", "scanned", "elapsed_us"),
    )
    return Result(
        columns=columns,
        types=types,
        rows=rows,
        stats=stats,
        other=_others(body, "columns", "types", "rows", "stats"),
    )


def _to_int(value: Any) -> int:
    """Reads a whole number of 64 bits. In JSON it is a text, so no program loses a digit."""
    number = int(value) if type(value) is str and _INT.fullmatch(value) else value
    if type(number) is not int or not -(1 << 63) <= number < 1 << 63:
        raise ValueError
    return number


def _to_link(value: Any) -> int:
    """Reads an id as a query gives it. It can be the 0 that the caller sent as a parameter."""
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError
    return _to_int(value)


def _to_id(value: Any) -> int:
    """Reads the id of a record. 0 is never one."""
    if (number := _to_link(value)) == 0:
        raise ValueError
    return number


def _to_decimal(value: Any) -> Decimal:
    # HonkDB sends a text. A JSON number could have an exponent such as 1e999999999, which needs
    # far more memory than its text when somebody writes it out.
    if type(value) is not str or _DECIMAL.fullmatch(value) is None:
        raise ValueError
    return Decimal(value)


def _to_float(value: Any) -> float:
    if type(value) not in (int, Decimal) or not math.isfinite(number := float(value)):
        raise ValueError
    return number


def _to_file(value: Any) -> Any:
    """An older server does not send the hash of a file. Then the member is missing."""
    if type(value) is dict and "sha256" in value:
        _to_hash(value["sha256"])
    return value


def _to_hash(value: Any) -> str:
    if type(value) is not str or _HASH.fullmatch(value) is None:
        raise ValueError
    return value


def converter(kind: str) -> Callable[[Any], Any] | None:
    if kind == "int":
        return _to_int
    if kind.startswith("link "):
        return _to_link
    if kind == "decimal" or kind.startswith("money "):
        return _to_decimal
    return {"float": _to_float, "json": _with_floats, "file": _to_file}.get(kind)


def convert_column(rows: list[list[Any]], at: int, convert: Callable[[Any], Any]) -> None:
    is_wrong = False
    try:
        for row in rows:
            if row[at] is not None:
                row[at] = convert(row[at])
    except (ValueError, ArithmeticError):
        is_wrong = True
    if is_wrong:
        raise _wrong(detail="a value does not fit its type")


def _with_floats(value: Any, to_float: Callable[[Any], float] = float) -> Any:
    """Gives a value of the type json the usual Python numbers."""
    if type(value) is Decimal:
        return to_float(value)
    if type(value) is list:
        return [_with_floats(part, to_float) for part in value]
    if isinstance(value, dict):
        return {name: _with_floats(part, to_float) for name, part in value.items()}
    return value


def _of_content(value: Any) -> Any:
    """Gives a part of the content the usual Python numbers."""
    try:
        return _with_floats(value, _to_float)
    except ValueError:
        pass
    # Python would read 1e999 as an infinite number.
    raise _wrong(detail="the answer has a number that is too large")


def _types(body: dict[str, Any]) -> Types:
    types = _get(body, "types", dict, {})
    for fields in types.values():
        if type(fields) is not dict or any(type(kind) is not str for kind in fields.values()):
            raise _wrong(detail="the answer has no valid 'types'")
    return types


def _typed(
    answer: Answer, entries: list[dict[str, Any]], types: Types, collection: str | None = None
) -> None:
    """Gives the values in the records their types. A value without a type stays as it is.

    An entry of the history of one record does not repeat its ``collection``.
    """
    is_wrong = False
    try:
        for at, entry in enumerate(entries):
            if at % 1000 == 999:
                answer.check_time()
            if "id" in entry:
                entry["id"] = _to_id(entry["id"])
            name = entry.get("collection", collection)
            fields = types.get(name, {}) if type(name) is str else {}
            for state in _STATES:
                # It is also None or "purged".
                values = entry.get(state)
                if type(values) is not dict:
                    continue
                for field, value in values.items():
                    kind = fields.get(field, "")
                    convert = _to_id if kind.startswith("link ") else converter(kind)
                    if convert is not None and value is not None:
                        values[field] = convert(value)
    except (ValueError, ArithmeticError):
        is_wrong = True
    if is_wrong:
        raise _wrong(detail="a value does not fit its type")


def _ids(body: dict[str, Any], is_replayed: bool) -> list[int | None]:
    ids = _get(body, "inserted_ids", list)
    try:
        # Only a repeated answer has a 0, for a record whose id the server does not give any more.
        return [None if is_replayed and value == "0" else _to_id(value) for value in ids]
    except ValueError:
        pass
    raise _wrong(detail="the answer has no valid 'inserted_ids'")


def _roles(source: dict[str, Any], name: str) -> list[str] | bool | None:
    """Returns the names of the roles, or if there is one, or ``None`` when it is not told."""
    if name not in source:
        return None
    if type(source[name]) is bool:
        return cast(bool, source[name])
    return _list_of(source, name, str)


def _added_fields(body: dict[str, Any]) -> list[AddedField]:
    return [
        AddedField(
            collection=_get(source, "collection", str),
            field=_get(source, "field", str),
            filled=_get(source, "filled", int),
            visible_to_roles=_roles(source, "visible_to_roles"),
            writable_by_roles=_roles(source, "writable_by_roles"),
            other=_others(
                source,
                "collection",
                "field",
                "filled",
                "visible_to_roles",
                "writable_by_roles",
            ),
        )
        for source in _list_of(body, "added_fields", dict, [])
    ]


def _second_links(body: dict[str, Any]) -> list[SecondLink]:
    return [
        SecondLink(
            collection=_get(source, "collection", str),
            field=_get(source, "field", str),
            target=_get(source, "target", str),
            use=_get(source, "use", str),
            other=_others(source, "collection", "field", "target", "use"),
        )
        for source in _list_of(body, "second_links", dict, [])
    ]


def _new_fields(
    body: dict[str, Any], is_told: bool
) -> tuple[list[AddedField] | None, list[SecondLink] | None]:
    """Reads the new fields. A member that the server should have sent and did not is ``None``."""
    is_told = is_told or "added_fields" in body
    return (
        _added_fields(body) if is_told else None,
        _second_links(body) if is_told or "second_links" in body else None,
    )


def _renamed(body: dict[str, Any], is_told: bool) -> list[Renamed] | None:
    """Reads the new names, or returns ``None`` when the server should have sent them."""
    if "renamed" not in body and not is_told:
        return None
    return [
        Renamed(
            collection=_get(source, "collection", str),
            field=None if source.get("field", 0) is None else _get(source, "field", str),
            to=_get(source, "to", str),
            rules_changed=_get(source, "rules_changed", int),
            links_changed=_get(source, "links_changed", int),
            rules=_told(source, "rules"),
            roles_not_changed=_told(source, "roles_not_changed"),
            other=_others(
                source,
                "collection",
                "field",
                "to",
                "rules_changed",
                "links_changed",
                "rules",
                "roles_not_changed",
            ),
        )
        for source in _list_of(body, "renamed", dict, [])
    ]


def _told(source: dict[str, Any], name: str) -> list[str] | None:
    """Returns the names, or ``None`` when the server did not tell if there are some."""
    return _list_of(source, name, str) if name in source else None


def _text(body: dict[str, Any], name: str) -> str | None:
    return _get(body, name, str) if name in body else None


def _record_id(source: dict[str, Any]) -> int:
    return _id_in(source, "id")


def _id_in(source: dict[str, Any], name: str) -> int:
    try:
        return _to_id(source.get(name))
    except ValueError:
        pass
    raise _wrong(detail=f"the answer has no valid '{name}'")


def _note_version(source: dict[str, Any]) -> int:
    if (version := _get(source, "version", int)) < 1:
        raise _wrong(detail="the answer has no valid 'version'")
    return version


def _saved_notes(body: dict[str, Any], count: int, is_tried: bool) -> list[SavedNote] | None:
    """Reads the notes, one for each ``remember``. Without them, a write can still be saved."""
    if "notes" not in body:
        return None if count else []
    sources = _list_of(body, "notes", dict)
    if len(sources) != count:
        # The program could take the id of another note.
        raise _wrong(detail="the answer has not one note for each 'remember'")
    return [
        SavedNote(
            # Only a dry run has a note without an id: a new one.
            id=None if is_tried and source.get("id", "") is None else _record_id(source),
            version=_note_version(source),
            changed=_get(source, "changed", bool),
            other=_others(source, "id", "version", "changed"),
        )
        for source in sources
    ]


def _content(body: dict[str, Any], sent: tuple[str, ...]) -> list[dict[str, Any]] | None:
    """Reads what the changes of a website did. Without it, a write can still be saved."""
    count = sum(name in _OF_CONTENT for name in sent)
    if "content" not in body:
        return None if count else []
    found = _list_of(body, "content", dict)
    # The program could take the id of another document. An operation can also be new.
    if not count <= len(found) <= len(sent):
        raise _wrong(detail="the answer has not one result for each change of the content")
    return [_of_content(one) for one in found]


def write(answer: Answer, sent: tuple[str, ...] = ()) -> WriteResult:
    body = _object(answer, _is_json_in_record)
    if body.get("committed") is not True:
        raise _wrong(detail="the answer does not say that the data is saved")
    is_replayed = answer.headers.get(b"honk-replayed") == b"yes"
    types, defaults = _types(body), _list_of(body, "defaults", dict, [])
    _typed(answer, defaults, types)
    # A repeated answer does not have them, also when the write added some.
    added_fields, second_links = _new_fields(body, not is_replayed and "add_fields" not in sent)
    return WriteResult(
        inserted_ids=_ids(body, is_replayed),
        change=_get(body, "change", int) if "change" in body else None,
        types=types,
        defaults=defaults,
        defaults_complete=_get(body, "defaults_complete", bool, True),
        triggers=_list_of(body, "triggers", dict, []),
        replayed=is_replayed,
        added_fields=added_fields,
        second_links=second_links,
        renamed=_renamed(body, not is_replayed and _RENAMES.isdisjoint(sent)),
        schema_kept=_get(body, "schema_kept", bool, False)
        if "schema_kept" in body or not is_replayed
        else None,
        note=_text(body, "note"),
        notes=_saved_notes(body, sent.count("remember"), False),
        content=_content(body, sent),
        other=_others(body, "committed", "inserted_ids", "change", *_BOTH, *_ONLY_WRITE),
    )


def _check_tried(body: dict[str, Any]) -> None:
    if body.get("dry_run") is not True or body.get("committed") is not False:
        # A server that does not know the member would save the changes.
        raise inner(
            UnknownOutcomeError(detail="invalid_answer. The answer is not the one of a dry run")
        )


def dry_run(answer: Answer, sent: tuple[str, ...] = ()) -> DryRunResult:
    body = _object(answer, _is_json_in_record)
    _check_tried(body)
    types, records = _types(body), _list_of(body, "records", dict)
    _typed(answer, records, types)
    added_fields, second_links = _new_fields(body, "add_fields" not in sent)
    return DryRunResult(
        types=types,
        records=records,
        more=_get(body, "more", int),
        triggers=_list_of(body, "triggers", dict, []),
        added_fields=added_fields,
        second_links=second_links,
        renamed=_renamed(body, _RENAMES.isdisjoint(sent)),
        schema_kept=_get(body, "schema_kept", bool, False),
        roles_changed=_told(body, "roles_changed"),
        outside=_text(body, "outside"),
        older_versions=_text(body, "older_versions"),
        reuse_risk=_text(body, "reuse_risk"),
        notes=_saved_notes(body, sent.count("remember"), True),
        content=_content(body, sent),
        other=_others(body, "committed", "dry_run", "records", "more", *_BOTH, *_ONLY_DRY_RUN),
    )


def _load_counts(body: dict[str, Any], sent: tuple[str, ...]) -> dict[str, int]:
    names = {"inserted": "insert", "updated": "update", "deleted": "delete"}
    counts = {name: _count(body, name) for name in names}
    if any(counts[name] != sent.count(kind) for name, kind in names.items()):
        raise _wrong(detail="the answer has not the numbers of the changes that were sent")
    return counts


def _refs(
    body: dict[str, Any], labels: frozenset[str], is_replayed: bool
) -> dict[str, int] | None:
    if is_replayed or "refs" not in body or body.get("refs_complete") is False:
        return None if labels else {}
    refs = _get(body, "refs", dict)
    try:
        if refs.keys() <= labels:
            return {label: _to_id(id) for label, id in refs.items()}
    except ValueError:
        pass
    raise _wrong(detail="the answer has no valid 'refs'")


def loaded(answer: Answer, sent: tuple[str, ...], labels: frozenset[str]) -> LoadResult:
    body = _object(answer)
    if body.get("committed") is not True or "dry_run" in body:
        raise _wrong(detail="the answer does not say that the data is saved")
    is_replayed = answer.headers.get(b"honk-replayed") == b"yes"
    return LoadResult(
        change=_get(body, "change", int) if "change" in body else None,
        **_load_counts(body, sent),
        refs=_refs(body, labels, is_replayed),
        replayed=is_replayed,
        other=_others(body, "committed", "change", *_LOAD, "refs", "refs_complete"),
    )


def tried_load(answer: Answer, sent: tuple[str, ...]) -> LoadDryRun:
    body = _object(answer)
    _check_tried(body)
    return LoadDryRun(
        **_load_counts(body, sent),
        roles_changed=_told(body, "roles_changed"),
        other=_others(body, "committed", "dry_run", *_LOAD, "roles_changed"),
    )


def _is_default(_: Any, place: Place) -> bool:
    """Is it the default of a field? It can have the type json."""
    names = (place[0], place[2], place[4]) if len(place) == 5 else ()
    return names == ("collections", "fields", "default")


def _or_none(source: dict[str, Any], name: str, kind: type[T]) -> T | None:
    """Reads a member that must be there and can be null."""
    return None if source.get(name, 0) is None else _get(source, name, kind)


def schema(answer: Answer) -> Schema:
    body = _object(answer, _is_default)
    caller = _get(body, "caller", dict)
    history = _or_none(body, "history", dict) if "history" in body else None
    return Schema(
        version=_get(body, "version", str),
        zone=_get(body, "zone", str),
        is_history_told="history" in body,
        history=None
        if history is None
        else SchemaHistory(days=_or_none(history, "days", int), other=_others(history, "days")),
        caller=SchemaCaller(
            name=_get(caller, "name", str),
            role=_get(caller, "role", str),
            database_role=_or_none(caller, "database_role", str),
            can_remember=_get(caller, "can_remember", bool, False),
            other=_others(caller, "name", "role", "database_role", "can_remember"),
        ),
        collections=[_collection(one) for one in _list_of(body, "collections", dict)],
        other=_others(body, "version", "zone", "history", "caller", "collections"),
    )


def _collection(source: dict[str, Any]) -> SchemaCollection:
    unique = _list_of(source, "unique_together", list, [])
    if any(type(name) is not str for group in unique for name in group):
        raise _wrong(detail="the answer has no valid 'unique_together'")
    if (count := _or_none(source, "count", int)) is not None:
        count = _count(source, "count")
    return SchemaCollection(
        name=_get(source, "name", str),
        access=_get(source, "access", str),
        memory=_get(source, "memory", bool, False),
        is_filtered=_get(source, "is_filtered", bool),
        count=count,
        fields=[_field(one) for one in _list_of(source, "fields", dict)],
        computed=[
            SchemaComputed(
                name=_get(one, "name", str),
                type=_get(one, "type", str),
                expression=_get(one, "expression", str),
                other=_others(one, "name", "type", "expression"),
            )
            for one in _list_of(source, "computed", dict)
        ],
        checks=[
            SchemaCheck(
                condition=_get(one, "condition", str),
                message=_text(one, "message"),
                other=_others(one, "condition", "message"),
            )
            for one in _list_of(source, "checks", dict, [])
        ],
        unique_together=unique,
        other=_others(source, *_COLLECTION),
    )


def _field(source: dict[str, Any]) -> SchemaField:
    return SchemaField(
        name=_get(source, "name", str),
        type=_get(source, "type", str),
        choices=_list_of(source, "choices", str, []),
        indexed=_get(source, "indexed", bool),
        required=_get(source, "required", bool),
        unique=_get(source, "unique", bool),
        default=_with_floats(source.get("default")),
        default_expression=_text(source, "default_expression"),
        auto=_text(source, "auto"),
        other=_others(source, *_FIELD),
    )


def remembered(answer: Answer) -> SavedNote:
    notes = write(answer, ("remember",)).notes
    if notes is None:
        raise _wrong(detail="the answer does not tell the saved note")
    return notes[0]


def forgotten(answer: Answer) -> None:
    write(answer)


def recalled(answer: Answer) -> RecallResult:
    body = _object(answer)
    notes = []
    for at, source in enumerate(_list_of(body, "notes", dict)):
        if at % 1000 == 999:
            answer.check_time()
        notes.append(_note(source))
    # The server leaves out an empty list.
    steps = _list_of(body, "steps", dict, [])
    if len(steps) > _MAX_STEPS:
        raise too_large("steps", _MAX_STEPS, "")
    return RecallResult(
        notes=notes,
        more=_get(body, "more", int),
        from_others=_get(body, "from_others", int),
        steps=[_step(one, at) for at, one in enumerate(steps)],
        other=_others(body, "notes", "more", "from_others", "steps"),
    )


def _score(value: Any) -> float:
    try:
        return _to_float(value)
    except (ValueError, ArithmeticError):
        pass
    raise _wrong(detail="the answer has no valid 'score'")


def _step(source: dict[str, Any], at: int) -> RecallStep:
    """Reads one step of a recall. ``at`` is its position."""
    if ("note" in source) == ("record" in source):
        raise _wrong(detail="a step has not one note or one record")
    before = _get(source, "from", int) if "from" in source else None
    if before is not None and not 0 <= before < at:
        # A program that follows the steps back must come to an end.
        raise _wrong(detail="the answer has no valid 'from'")
    return RecallStep(
        note=_id_in(source, "note") if "note" in source else None,
        record=_get(source, "record", str) if "record" in source else None,
        by=_get(source, "by", str),
        from_step=before,
        score=_score(source["score"]) if "score" in source else None,
        other=_others(source, "note", "record", "by", "from", "score"),
    )


def content(answer: Answer) -> ContentResult:
    body = _object(answer)
    place = _get(body, "next", dict) if body.get("next") is not None else None
    if place is not None and all(value is None for value in place.values()):
        # With such a place, a loop would read the same part again.
        raise _wrong(detail="the answer has no valid 'next'")
    body = _of_content(body)
    return ContentResult(answer=body, next=body.get("next"))


def _note_links(source: dict[str, Any]) -> list[int]:
    try:
        return [_to_id(id) for id in _get(source, "links", list, [])]
    except ValueError:
        pass
    raise _wrong(detail="the answer has no valid 'links' of a note")


def _note(source: dict[str, Any]) -> Note:
    texts = {name: _get(source, name, str) for name in _NOTE}
    texts |= {name: _get(source, name, str) for name in _MORE if name in source}
    return Note(
        id=_record_id(source),
        version=_note_version(source),
        pinned=_get(source, "pinned", bool, False),
        links=_note_links(source),
        record=_id_in(source, "record") if "record" in source else None,
        cites=_list_of(source, "cites", str, []),
        other=_others(source, *_NOTE_PARTS, *_NOTE, *_MORE),
        **texts,
    )


def tried_pattern(answer: Answer, count: int, has_field: bool) -> PatternResult:
    body = _object(answer)
    parts = [
        PatternPart(
            start=_count(source, "start"),
            end=_count(source, "end"),
            level=_count(source, "level"),
            text=_get(source, "text", str),
            other=_others(source, "start", "end", "level", "text"),
        )
        for source in _list_of(body, "parts", dict)
    ]
    values = [
        PatternFit(**_fit(source), other=_others(source, "fits", "stops_at"))
        for source in _list_of(body, "values", dict)
    ]
    if len(values) != count:
        raise _wrong(detail="the answer has not one result for each text")
    if has_field != ("column" in body):
        # Without this check, a program could believe that the field was tried.
        raise _wrong(detail="the answer does not fit the question about a field")
    return PatternResult(
        parts=parts,
        values=values,
        column=_pattern_column(_get(body, "column", dict)) if has_field else None,
        other=_others(body, "parts", "values", "column"),
    )


def _count(source: dict[str, Any], name: str) -> int:
    if (number := _get(source, name, int)) < 0:
        raise _wrong(detail=f"the answer has no valid '{name}'")
    return number


def _fit(source: dict[str, Any]) -> dict[str, Any]:
    fits = _get(source, "fits", bool)
    stops_at = _count(source, "stops_at") if "stops_at" in source else None
    if fits and stops_at is not None:
        raise _wrong(detail="the answer has a text that fits and does not fit")
    return {"fits": fits, "stops_at": stops_at}


def _pattern_column(source: dict[str, Any]) -> PatternColumn:
    examples = [
        PatternExample(
            id=_record_id(one),
            value=_get(one, "value", str),
            cut=_get(one, "cut", bool),
            **_fit(one),
            other=_others(one, "id", "value", "cut", "fits", "stops_at"),
        )
        for one in _list_of(source, "examples", dict)
    ]
    return PatternColumn(
        fits=_count(source, "fits"),
        breaks=_count(source, "breaks"),
        empty=_count(source, "empty"),
        examples=examples,
        condition=_get(source, "condition", str),
        other=_others(source, "fits", "breaks", "empty", "examples", "condition"),
    )


def history(answer: Answer, collection: str | None = None) -> HistoryPage:
    body = _object(answer, lambda all_, place: _is_json_in_record(all_, place, collection))
    name = "states" if "states" in body else "changes"
    types, entries = _types(body), _list_of(body, name, dict)
    _typed(answer, entries, types, collection)
    return HistoryPage(
        types=types,
        entries=entries,
        more=_get(body, "more", int),
        other=_others(body, "types", name, "more"),
    )


def upload(answer: Answer) -> int | None:
    body = _object(answer)
    if body.get("committed") is not True:
        raise _wrong(detail="the answer does not say that the data is saved")
    change = body.get("change")
    return None if change is None else _get(body, "change", int)


def download(answer: Answer) -> Download:
    header = answer.headers.get(b"content-disposition", b"")
    start = b"attachment; filename*=UTF-8''"
    name = None
    if header.startswith(start):
        coded = header[len(start) :]
        if re.fullmatch(rb"(?:[A-Za-z0-9._-]|%[0-9A-F]{2})+", coded):
            raw = re.sub(rb"%(..)", lambda code: bytes([int(code[1], 16)]), coded)
            name = raw.decode("utf-8", "replace")
    if name is None:
        raise _wrong(detail="the answer is not a file of HonkDB")
    return Download(
        name=name, size=answer.size, content=answer.body, sha256=_checked_hash(answer)
    )


def _checked_hash(answer: Answer) -> str | None:
    """Compares the hash of the server with the received bytes. An older server sends none."""
    header = answer.headers.get(b"honk-file-sha256")
    if header is None:
        return None
    wanted = header.decode("latin-1")
    if not _HASH.fullmatch(wanted):
        raise _wrong(detail="the answer has no valid hash of the file")
    if not answer.has_hash(wanted):
        raise _wrong("file_hash_mismatch", detail="the file is not the one that the server has")
    return wanted


def without_content(download: Download) -> Download:
    """The bytes are in the file, so an empty content would be wrong."""
    return dataclasses.replace(download, content=None)


def next_page(page: HistoryPage, before: int | None) -> int:
    """Returns ``before`` for the next page of the log."""
    last = page.entries[-1].get("change")
    if type(last) is not int or (before is not None and last >= before):
        # Without this check, a wrong server could keep the loop running for ever.
        raise ProtocolError(operation="history", detail="the changes are not in their order")
    return last


def key_time(answer: Answer) -> int | None:
    """Reads for how many seconds the server knows the key of a write, or ``None``."""
    return _key_seconds(_object(answer))


def _key_seconds(body: dict[str, Any]) -> int | None:
    keys = body.get("idempotency")
    if keys is None:
        return None
    seconds = keys.get("seconds") if type(keys) is dict else False
    if seconds is not None and (type(seconds) is not int or seconds < 1):
        raise _wrong(detail="the answer has no valid 'idempotency'")
    return seconds


def _limit(body: dict[str, Any], name: str) -> int | None:
    limits = _get(body, "limits", dict, {})
    return _count(limits, name) if name in limits else None


def info(answer: Answer) -> ServerInfo:
    body = _object(answer)
    return ServerInfo(
        version=_get(body, "version", str),
        schema_changes=_list_of(body, "schema_changes", str, []),
        key_seconds=_key_seconds(body),
        memory=_get(body, "memory", bool, False),
        request_bytes=_limit(body, "request_bytes"),
        load_bytes=_limit(body, "load_bytes"),
        other=_others(body, "version", "schema_changes", "idempotency", "memory"),
    )


def text(answer: Answer) -> str:
    return answer.body.decode("utf-8", "replace")


def backup(answer: Answer) -> BackupResult:
    body = _object(answer)
    return BackupResult(
        file=_get(body, "file", str),
        records=_get(body, "records", int),
        other=_others(body, "file", "records"),
    )


def server_error(answer: Answer) -> tuple[str | None, ServerMessage | None]:
    """Returns the code and the message, or two times ``None`` when another program answered.

    An answer with a repeated name can say two things, so it is an error.
    """
    try:
        return error_of(_object(answer))
    except ProtocolError as wrong:
        # Without its mark, the error comes from a function of the program.
        if wrong.code == "repeated_name" or not wrong._is_inner:
            raise
        return None, None


def error_of(body: dict[str, Any]) -> tuple[str | None, ServerMessage]:
    """Reads the member ``error`` of an answer, or of a line of an export."""
    error = _get(body, "error", dict)
    message = _get(error, "message", str)
    code, hint = error.get("code"), error.get("hint")
    start, end, position = error.get("start"), error.get("end"), error.get("position")
    has_place = type(start) is int and type(end) is int and 0 <= start <= end
    return (
        # The text of an error has the code, so it must not be a way for other text.
        code if type(code) is str and _CODE.fullmatch(code) else None,
        ServerMessage(
            message,
            hint if type(hint) is str else None,
            position if type(position) is int else None,
            start if has_place else None,
            end if has_place else None,
        ),
    )


def request_id(answer: Answer) -> str | None:
    value = answer.headers.get(b"honk-request-id", b"")
    return value.decode("ascii") if re.fullmatch(rb"[0-9a-f]{32}", value) else None
