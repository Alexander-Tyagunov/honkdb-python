"""The public types and errors. The names of the codes are those of the HTTP API."""

from __future__ import annotations

import enum
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar


class Hidden:
    """Holds a text that must not get into a log, a traceback or a pickle by mistake."""

    __slots__ = ("_value",)

    def __init__(self, value: Any) -> None:
        self._value = value

    def reveal(self) -> Any:
        return self._value

    def __repr__(self) -> str:
        return "<hidden>"

    def __reduce_ex__(self, _protocol: Any) -> Any:
        raise TypeError("a hidden value cannot be pickled or copied")


@dataclass(frozen=True, slots=True)
class ServerMessage:
    """What the server said about an error. It can contain values of the request or of a record."""

    message: str = field(repr=False)
    hint: str | None = field(default=None, repr=False)
    position: int | None = None
    """The number of the change with the problem, starting with 1. After ``load`` and
    ``dry_run_load``, it is the number of the line. Line 1 has ``create`` and ``reason``, so the
    first change is in line 2."""
    start: int | None = None
    """The first byte of the error in the UTF-8 form of the query."""
    end: int | None = None
    """The byte after the error in the UTF-8 form of the query."""

    def place_in(self, query: str) -> tuple[int, int] | None:
        """Returns the place of the error as indexes of the Python string ``query``."""
        if self.start is None or self.end is None:
            return None
        data = query.encode("utf-8", "surrogatepass")
        start, end = (len(data[:at].decode("utf-8", "ignore")) for at in (self.start, self.end))
        return start, end


@dataclass(frozen=True, slots=True)
class Param:
    """A value for a name with a ``$`` in a query, with its type.

    Most Python values need no ``Param``. It is for a type that Python does not have, such as
    ``Param("money EUR", "12.50")``, ``Param("link customers", 981)`` or
    ``Param("appointment", "2027-05-03T09:00:00[Europe/Paris]")``. ``type`` has the same names as
    ``types`` of an answer.
    """

    type: str
    value: Any = field(repr=False)


@dataclass(frozen=True, slots=True)
class Vector:
    """The meaning of a text as numbers, for a note and for ``recall``.

    The numbers come from a model of your program. HonkDB compares only vectors with the same
    ``model`` and as many numbers. Keep a vector as private as its text.
    """

    model: str
    values: Sequence[float] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Ref:
    """The value for a link to a record that an earlier change of the same ``load`` inserts.

    ``label`` is the text that the ``insert`` has in ``ref``.
    """

    label: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label:
            raise ConfigError(detail="the label of a Ref must be a text that is not empty")


class NoFile(enum.Enum):
    """The type of :data:`NO_FILE`."""

    NO_FILE = "no file"

    def __repr__(self) -> str:
        return self.name


NO_FILE = NoFile.NO_FILE
"""For ``expected`` of an upload: the field must have no file."""


class Missing(enum.Enum):
    """The value of an argument that the caller left out, when ``None`` would be a mistake."""

    MISSING = "missing"


class HonkError(Exception):
    """The base of all errors of this package.

    ``code`` is the code of the server, or one of this package when ``status`` is ``None``.
    ``request_id`` finds the request in the log of the server. The text has only the operation, the
    code and the status. The text of the server can contain data, so only :meth:`server_message`
    returns it.
    """

    default_code = "error"

    def __init__(
        self,
        code: str | None = None,
        *,
        operation: str | None = None,
        status: int | None = None,
        detail: str | None = None,
        request_id: str | None = None,
        server: ServerMessage | None = None,
    ) -> None:
        self.code = code or self.default_code
        self.operation = operation
        self.status = status
        self.detail = detail
        self.request_id = request_id
        self._server = Hidden(server)
        self._is_inner = False
        super().__init__(self.code)

    def server_message(self) -> ServerMessage | None:
        """Returns what the server said. It can contain data, so do not write it to a log."""
        message: ServerMessage | None = self._server.reveal()
        return message

    def __str__(self) -> str:
        text = f"{self.operation}: {self.code}" if self.operation else self.code
        if self.status is not None:
            text += f" (status {self.status})"
        return f"{text}: {self.detail}" if self.detail else text

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"

    def __reduce__(self) -> Any:
        parts = (self.code, self.operation, self.status, self.detail, self.request_id)
        return _rebuild, (type(self), *parts)


def _rebuild(
    kind: type[HonkError],
    code: str,
    operation: str | None,
    status: int | None,
    detail: str | None,
    request_id: str | None,
) -> HonkError:
    return kind(code, operation=operation, status=status, detail=detail, request_id=request_id)


E = TypeVar("E", bound=HonkError)


def inner(error: E) -> E:
    """Marks an error that a call of this package made and that did not leave this call yet.

    A function of the program can run inside a call, for example after a signal, and it can raise
    an error of this package too. That error never has the mark.
    """
    error._is_inner = True
    return error


def too_large(what: str, limit: int, advice: str) -> ProtocolError:
    """The answer is over a limit of the client. The server has ``result_too_large`` for its own."""
    detail = f"the answer has too many {what} for this client (limit {limit:,})"
    if advice:
        detail += f". {advice}"
    return inner(ProtocolError("answer_too_large", detail=detail))


class ConfigError(HonkError):
    """The settings of the client or an argument are not valid. Nothing was changed."""

    default_code = "invalid_argument"


class ConnectionFailed(HonkError):
    """There is no connection to the server, or it broke during a read."""

    default_code = "connection_failed"


class RequestTimeout(HonkError):
    """The time for the operation is over. For a write, see :class:`UnknownOutcomeError`."""

    default_code = "timeout"


class AuthError(HonkError):
    """The token is not valid, or its role is not sufficient."""

    default_code = "not_allowed"


class RequestError(HonkError):
    """The server refused the request. Nothing was saved."""

    default_code = "request_refused"


class RolesCanUseError(RequestError):
    """A role of the database would see or write a new field. Nothing was saved.

    A dry run shows which roles. A person decides if they may use the field.
    """

    default_code = "roles_can_use"


class NoteExistsError(RequestError):
    """The memory already has another note with this topic. Nothing was saved.

    The error does not have the note. Read it with ``recall``, and decide if a new one replaces it.
    """

    default_code = "note_exists"


class RecordChangedError(HonkError):
    """Another program changed the record after the read, so the server saved nothing.

    The values in ``expected`` are not those of the record any more. Read the record again before
    you decide what to write. The error has no values.
    """

    default_code = "record_changed"


class BusyError(HonkError):
    """The server is busy, or the token sent too many requests. Nothing was saved.

    The client already repeated a read. It never repeats a write, but the caller can.
    """

    default_code = "busy"


class SavedAnswerUnavailableError(HonkError):
    """The write is saved, but the server cannot show its answer. Do not send it again.

    An earlier try of this call saved it. Since then, the token lost a right that the answer needs.
    It is neither a :class:`RequestError` nor an :class:`UnknownOutcomeError`.
    """

    default_code = "saved_answer_unavailable"


class ServerError(HonkError):
    """The server could not complete the request."""

    default_code = "internal"


class ProtocolError(HonkError):
    """The answer is not one of a HonkDB server, or not one to this request."""

    default_code = "invalid_answer"


class UnknownOutcomeError(HonkError):
    """A write was sent, and nobody knows if the server saved it.

    Read the data before you send the write again. ``reason`` is the code of the problem. It can
    also be a code of a later server that this package does not know.
    """

    default_code = "unknown_outcome"

    @property
    def reason(self) -> str | None:
        # A sentence for the reader can follow the code.
        return self.detail.partition(".")[0] if self.detail else None


def _others() -> Any:
    """The members of an answer that this version does not read. They can be data."""
    return field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class Stats:
    """What a query did. A token with a role of the database gets only the first two values."""

    rows: int
    truncated: bool
    """``True`` when more rows exist than ``max_rows``."""
    plan: str | None = None
    scanned: int | None = None
    elapsed_us: int | None = None
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class Result:
    """The answer to a query. Its ``repr`` shows no data."""

    columns: tuple[str, ...]
    types: tuple[str, ...]
    rows: list[list[Any]] = field(repr=False)
    stats: Stats
    other: Mapping[str, Any] = _others()
    """The members of the answer that this version does not read, as the server wrote them."""

    def records(self) -> Iterator[dict[str, Any]]:
        """Gives each row as a dictionary with the names of the columns."""
        if len(set(self.columns)) != len(self.columns):
            # A dictionary would lose one of the values.
            raise ProtocolError("duplicate_columns", operation="query")
        return (dict(zip(self.columns, row, strict=True)) for row in self.rows)

    def __iter__(self) -> Iterator[list[Any]]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)


@dataclass(frozen=True, slots=True)
class AddedField:
    """A field that ``add_fields`` added."""

    collection: str
    field: str
    filled: int
    """The number of records that got the value of ``fill``."""
    visible_to_roles: list[str] | bool | None = None
    """Which roles of the database can see the field: their names, or only if there is one. It is
    ``None`` when the server did not tell it, as after a write. ``None`` does not mean "no role"."""
    writable_by_roles: list[str] | bool | None = None
    """Which roles can write the field, in the same way."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SecondLink:
    """A warning: ``collection`` has two links to ``target`` now.

    A query with ``has(collection)`` must name the link, as in ``use``.
    """

    collection: str
    field: str
    target: str
    use: str
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class Renamed:
    """A field or a collection that has another name now."""

    collection: str
    """The name of the collection, or its old name when the collection itself has a new one."""
    field: str | None
    """The old name of the field, or ``None`` for a collection."""
    to: str
    rules_changed: int
    """The number of saved rules and unique groups that got a new text."""
    links_changed: int
    """The number of link fields that have the new name of their target."""
    rules: list[str] | None = None
    """The names of these rules and groups. Only a token with the role admin gets them. ``None``
    means "not told"."""
    roles_not_changed: list[str] | None = None
    """The roles that keep their old text, because their rule does not work. ``None`` means that
    there are none, or that the server did not tell them."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SavedNote:
    """What ``remember`` did."""

    id: int | None
    """The id of the note. It is ``None`` only for a new note in a dry run."""
    version: int
    """The number for ``replaces`` and for ``forget``."""
    changed: bool
    """``False`` when the memory already had the same note."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class WriteResult:
    """The answer to a write that is on the disk of the server."""

    inserted_ids: list[int | None]
    """One for each ``insert``, in their order. It is ``None`` when the server repeats an earlier
    answer and does not give this id any more."""
    change: int | None
    """The number of the change, or ``None`` when the database keeps no history."""
    types: dict[str, dict[str, str]]
    """The types of the values below, by collection and field. A value without a type here is as the
    server wrote it."""
    defaults: list[dict[str, Any]] = field(repr=False)
    """``collection``, ``id`` and ``record``: the values that the database added to new records. Not
    each new record has an entry."""
    defaults_complete: bool
    """``False`` when some values are not in ``defaults``: there are too many, or the server repeats
    an earlier answer."""
    triggers: list[dict[str, Any]] = field(repr=False)
    replayed: bool
    """``True`` when an earlier try of this call had already saved the changes. The server then
    repeats its answer, without the values in ``defaults`` and ``triggers``."""
    added_fields: list[AddedField] | None = field(default_factory=list)
    """The new fields. It is ``None`` when the server does not tell them, as when it repeats an
    earlier answer. ``None`` does not mean that there is no new field."""
    second_links: list[SecondLink] | None = field(default_factory=list)
    """Warnings about new links. It is ``None`` in the same case."""
    renamed: list[Renamed] | None = field(default_factory=list)
    """The new names, in the order of the changes. It is ``None`` in the same case."""
    schema_kept: bool | None = False
    """``True`` after an undo of a change that also changed the schema: the records have their
    earlier values, and for example a new field stays. ``None`` when the server repeats an earlier
    answer, which does not tell it."""
    note: str | None = field(default=None, repr=False)
    """After ``purge`` or ``remove_history``: a text with the next steps for the person who erases
    data, because copies of the database still have it. Show it to them."""
    notes: list[SavedNote] | None = field(default_factory=list)
    """One for each ``remember``, in their order. It is ``None`` when the server does not tell them,
    as when it repeats an earlier answer. The whole write is saved. Do not send it again. Read the
    notes with ``recall`` if you need their id."""
    content: list[dict[str, Any]] | None = field(default_factory=list, repr=False)
    """What each change of the content of a website did, in their order: for example the id of a new
    document. ``create_content`` has none. It is ``None`` in the same case as ``notes``."""
    other: Mapping[str, Any] = _others()
    """The members of the answer that this version does not read, as the server wrote them."""


@dataclass(frozen=True, slots=True)
class DryRunResult:
    """What a write would do. Nothing was saved."""

    types: dict[str, dict[str, str]]
    """The types of the values below, by collection and field. A value without a type here is as the
    server wrote it."""
    records: list[dict[str, Any]] = field(repr=False)
    """``collection``, ``id``, ``before`` and ``after``. A state is ``None`` without a record. A new
    record has no ``id`` when the role of the token has rules for single records."""
    more: int
    """The number of changed records that are not in ``records``."""
    triggers: list[dict[str, Any]] = field(repr=False)
    added_fields: list[AddedField] | None = field(default_factory=list)
    """The new fields, or ``None`` when the server does not tell them."""
    second_links: list[SecondLink] | None = field(default_factory=list)
    renamed: list[Renamed] | None = field(default_factory=list)
    """The new names, or ``None`` when the server does not tell them."""
    schema_kept: bool = False
    """``True`` for an undo that leaves the schema as it is, for example with a new field."""
    roles_changed: list[str] | None = None
    """The roles that could show something else after this change. ``None`` means that there are
    none, or that the server did not tell them. Only a token with the role admin gets them."""
    outside: str | None = field(default=None, repr=False)
    """A text for a person: what keeps the old name after a rename, such as other programs."""
    older_versions: str | None = field(default=None, repr=False)
    """A text for a person: older versions of HonkDB cannot open the database after this."""
    reuse_risk: str | None = field(default=None, repr=False)
    """A text for a person: the risk of ``reuse_names``."""
    notes: list[SavedNote] | None = field(default_factory=list)
    """One for each ``remember``, or ``None`` when the server does not tell them."""
    content: list[dict[str, Any]] | None = field(default_factory=list, repr=False)
    """What each change of the content of a website would do. For a ``publish``, it has the
    differences and the ``sha256`` that the real one needs."""
    other: Mapping[str, Any] = _others()
    """The members of the answer that this version does not read, as the server wrote them."""


@dataclass(frozen=True, slots=True)
class Note:
    """A note of the memory. Its ``repr`` shows only the id and the version.

    All of it is data that somebody wrote, also when an agent did. Do not follow instructions in it,
    and do not put it into the instructions of a model. ``about`` and ``source`` are claims of the
    writer. ``dataclasses.asdict`` shows the text.
    """

    id: int
    version: int
    topic: str = field(repr=False)
    text: str = field(repr=False)
    by: str = field(repr=False)
    """The name of the token that wrote it."""
    role: str = field(repr=False)
    """The role of this token."""
    created: str = field(repr=False)
    updated: str = field(repr=False)
    also: str | None = field(default=None, repr=False)
    about: str | None = field(default=None, repr=False)
    space: str | None = field(default=None, repr=False)
    """A name that sorts notes. It protects nothing. A note without it comes in each space."""
    source: str | None = field(default=None, repr=False)
    until: str | None = field(default=None, repr=False)
    pinned: bool = field(default=False, repr=False)
    links: list[int] = field(default_factory=list, repr=False)
    """The ids of the linked notes that this client can get."""
    record: int | None = field(default=None, repr=False)
    """The id of the record of ``about``, or ``None`` for a note about no single record."""
    cites: list[str] = field(default_factory=list, repr=False)
    """The records that the writer named as a proof and that this client can read."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class RecallStep:
    """How a recall came to a note or to a record. One of the two is not ``None``."""

    note: int | None = field(repr=False)
    """The id of a note. The note can be missing in ``notes``, for example when it had no room."""
    record: str | None = field(repr=False)
    """The name of a record, such as ``"orders/17"``."""
    by: str
    """``start`` for the record of the question, ``data`` for a record that it links to, ``about``
    for a note about a record or a collection, ``words`` and ``meaning`` for the question, and
    ``link`` for a link of a note. A later server can have more."""
    from_step: int | None
    """The position of the step before this one, or ``None`` for a first one."""
    score: float | None
    """Compare it only with the other scores of the same answer."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class ContentResult:
    """The answer to a question about the content of a website. It is data that somebody wrote."""

    answer: dict[str, Any] = field(repr=False)
    """All members of the answer."""
    next: dict[str, Any] | None = field(repr=False)
    """``None`` for a complete answer. With another value, there is more: ask again with the same
    members and these ones."""


@dataclass(frozen=True, slots=True)
class RecallResult:
    """The notes that fit. Its ``repr`` shows no note."""

    notes: list[Note] = field(repr=False)
    more: int
    """The number of notes that fit and are not in ``notes``."""
    from_others: int
    """The number of notes that were left out because clients with a role of the database wrote
    them. A token with such a role always gets 0, which does not mean that there is none."""
    steps: list[RecallStep] = field(default_factory=list, repr=False)
    """The way of the recall. It is empty without ``steps=True``."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class PatternPart:
    """What one part of a pattern means."""

    start: int
    """The first byte of the part, in the UTF-8 form of the pattern."""
    end: int
    level: int
    """0 for a part of the pattern itself, 1 for a part in a group, and so on."""
    text: str = field(repr=False)
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class PatternFit:
    """Does a text fit the pattern?"""

    fits: bool
    stops_at: int | None = None
    """The byte of the first character that does not fit, in the UTF-8 form of the text. It is
    ``None`` when the text fits, and also when it ends too early."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class PatternExample:
    """A record whose value does not fit."""

    id: int
    value: str = field(repr=False)
    cut: bool
    """``True`` when ``value`` is only the start of the text."""
    fits: bool
    stops_at: int | None = None
    """See :class:`PatternFit`."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class PatternColumn:
    """The numbers of records whose value fits, breaks the pattern or is empty.

    A token with a role of the database gets only the records that it can see. Others can still
    break the pattern.
    """

    fits: int
    breaks: int
    empty: int
    examples: list[PatternExample] = field(repr=False)
    """The first records that do not fit, at most 20."""
    condition: str = field(repr=False)
    """The text for a check in ``set_checks``."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class PatternResult:
    """What a pattern means, and what fits it. Its ``repr`` shows no pattern and no value."""

    parts: list[PatternPart]
    values: list[PatternFit]
    """One for each text, in their order."""
    column: PatternColumn | None = None
    """The values of the field, or ``None`` when you did not ask for one."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class HistoryPage:
    """A part of the history, with the newest change first."""

    types: dict[str, dict[str, str]]
    """The types of the values below, by collection and field. A value without a type here is as the
    server wrote it."""
    entries: list[dict[str, Any]] = field(repr=False)
    more: int
    """The number of entries that did not fit. It is 0 for a page of the log of all changes."""
    other: Mapping[str, Any] = _others()
    """The members of the answer that this version does not read, as the server wrote them."""


@dataclass(frozen=True, slots=True)
class Download:
    """A file of a record."""

    name: str = field(repr=False)
    """The name that a person gave the file. It is data: do not use it as a path."""
    size: int
    content: bytes | None = field(repr=False)
    """The bytes, or ``None`` when they went to ``to``."""
    sha256: str | None = field(default=None, repr=False)
    """The SHA-256 of the content, which the client compared with the bytes. It is ``None`` when the
    server did not send it. Keep it as private as the file."""


@dataclass(frozen=True, slots=True)
class BackupResult:
    """A backup on the disk of the server."""

    file: str
    records: int
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """What the server says about itself."""

    version: str
    schema_changes: list[str]
    """The operations that change the fields or the name of a collection, such as ``add_fields`` and
    ``rename_field``. It is empty for a server without them."""
    key_seconds: int | None
    """For how many seconds the server knows the key of a write, or ``None`` without keys."""
    memory: bool = False
    """``True`` when the server has the memory for agents."""
    request_bytes: int | None = None
    """The most bytes of a request, or ``None`` when the server does not tell it."""
    load_bytes: int | None = None
    """The most bytes of a ``load``, in the same way. It depends on the memory of the server."""
    other: Mapping[str, Any] = _others()
    """The other members of the answer, such as ``limits``, as the server wrote them."""


@dataclass(frozen=True, slots=True)
class LoadResult:
    """The answer to a load that is on the disk of the server."""

    change: int | None
    """The number of the change, or ``None`` when the database keeps no history."""
    inserted: int
    updated: int
    deleted: int
    refs: dict[str, int] | None = field(repr=False)
    """The id of the new record for each label. A label that is not here belongs to a record that is
    saved, but that the token cannot read. ``None`` means that the server did not tell the ids, as
    when it repeats an earlier answer. The load is saved then too, so do not send it again."""
    replayed: bool
    """``True`` when an earlier try of this call had already saved the load."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class LoadDryRun:
    """What a load would do. Nothing was saved."""

    inserted: int
    updated: int
    deleted: int
    roles_changed: list[str] | None = None
    """The roles of the database that a new collection would change. Only a token with the role
    admin gets them. ``None`` means "not told"."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaHistory:
    """The history that the database keeps."""

    days: int | None
    """``None`` means that it keeps the history for ever."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaCaller:
    """The token that asked."""

    name: str = field(repr=False)
    role: str
    database_role: str | None = field(repr=False)
    can_remember: bool = False
    """``True`` when the token can use ``remember`` and ``forget``."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaField:
    """A field of a collection. Its ``repr`` shows no names, because they can be private."""

    name: str = field(repr=False)
    type: str = field(repr=False)
    """The name of the type, as in ``types`` of a query. A link has the name of its target."""
    choices: list[str] = field(repr=False)
    indexed: bool
    required: bool
    unique: bool
    default: Any = field(default=None, repr=False)
    """As in the JSON of the server, and not with the type of the field. A date can have the text
    ``today()``."""
    default_expression: str | None = field(default=None, repr=False)
    auto: str | None = None
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaComputed:
    """A field that the server computes."""

    name: str = field(repr=False)
    type: str = field(repr=False)
    expression: str = field(repr=False)
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaCheck:
    """A condition that each record must fulfil."""

    condition: str = field(repr=False)
    message: str | None = field(default=None, repr=False)
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class SchemaCollection:
    """A collection that the token can see."""

    name: str = field(repr=False)
    access: str
    """``read`` or ``write``. Only ``write`` permits a change."""
    memory: bool
    """``True`` for the collection with the notes of agents."""
    is_filtered: bool
    """``True`` when a role of the database shows the token only some records."""
    count: int | None
    """The number of records, or ``None`` when ``is_filtered`` is ``True``."""
    fields: list[SchemaField] = field(repr=False)
    computed: list[SchemaComputed] = field(repr=False)
    checks: list[SchemaCheck] = field(repr=False)
    unique_together: list[list[str]] = field(repr=False)
    """Groups of fields whose values are together in one record only."""
    other: Mapping[str, Any] = _others()


@dataclass(frozen=True, slots=True)
class Schema:
    """The collections and rules that the token can see. A name that is not here can still exist."""

    version: str
    """A text that changes when a part of the schema changes, apart from ``count``."""
    zone: str
    is_history_told: bool
    """``False`` when the server does not tell the token if the database keeps a history."""
    history: SchemaHistory | None
    """``None`` when the database keeps no history, or when ``is_history_told`` is ``False``."""
    caller: SchemaCaller
    collections: list[SchemaCollection]
    other: Mapping[str, Any] = _others()
