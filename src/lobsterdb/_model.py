"""The public types and errors. The names of the codes are those of the HTTP API."""

from __future__ import annotations

from collections.abc import Iterator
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
    """The number of the change with the problem, starting with 1."""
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


class LobsterError(Exception):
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
    kind: type[LobsterError],
    code: str,
    operation: str | None,
    status: int | None,
    detail: str | None,
    request_id: str | None,
) -> LobsterError:
    return kind(code, operation=operation, status=status, detail=detail, request_id=request_id)


E = TypeVar("E", bound=LobsterError)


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


class ConfigError(LobsterError):
    """The settings of the client or an argument are not valid. Nothing was changed."""

    default_code = "invalid_argument"


class ConnectionFailed(LobsterError):
    """There is no connection to the server, or it broke during a read."""

    default_code = "connection_failed"


class RequestTimeout(LobsterError):
    """The time for the operation is over. For a write, see :class:`UnknownOutcomeError`."""

    default_code = "timeout"


class AuthError(LobsterError):
    """The token is not valid, or its role is not sufficient."""

    default_code = "not_allowed"


class RequestError(LobsterError):
    """The server refused the request. Nothing was saved."""

    default_code = "request_refused"


class RecordChangedError(LobsterError):
    """Another program changed the record after the read, so the server saved nothing.

    The values in ``expected`` are not those of the record any more. Read the record again before
    you decide what to write. The error has no values.
    """

    default_code = "record_changed"


class BusyError(LobsterError):
    """The server is busy, or the token sent too many requests. Nothing was saved.

    The client already repeated a read. It never repeats a write, but the caller can.
    """

    default_code = "busy"


class ServerError(LobsterError):
    """The server could not complete the request."""

    default_code = "internal"


class ProtocolError(LobsterError):
    """The answer is not one of a LobsterDB server, or not one to this request."""

    default_code = "invalid_answer"


class UnknownOutcomeError(LobsterError):
    """A write was sent, and nobody knows if the server saved it.

    Read the data before you send the write again. ``reason`` is the code of the problem.
    """

    default_code = "unknown_outcome"

    @property
    def reason(self) -> str | None:
        return self.detail


@dataclass(frozen=True, slots=True)
class Stats:
    """What a query did. A token with a role of the database gets only the first two values."""

    rows: int
    truncated: bool
    """``True`` when more rows exist than ``max_rows``."""
    plan: str | None = None
    scanned: int | None = None
    elapsed_us: int | None = None


@dataclass(frozen=True, slots=True)
class Result:
    """The answer to a query. Its ``repr`` shows no data."""

    columns: tuple[str, ...]
    types: tuple[str, ...]
    rows: list[list[Any]] = field(repr=False)
    stats: Stats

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


@dataclass(frozen=True, slots=True)
class HistoryPage:
    """A part of the history, with the newest change first."""

    types: dict[str, dict[str, str]]
    """The types of the values below, by collection and field. A value without a type here is as the
    server wrote it."""
    entries: list[dict[str, Any]] = field(repr=False)
    more: int
    """The number of entries that did not fit. It is 0 for a page of the log of all changes."""


@dataclass(frozen=True, slots=True)
class Download:
    """A file of a record."""

    name: str = field(repr=False)
    """The name that a person gave the file. It is data: do not use it as a path."""
    size: int
    content: bytes | None = field(repr=False)
    """The bytes, or ``None`` when they went to ``to``."""


@dataclass(frozen=True, slots=True)
class BackupResult:
    """A backup on the disk of the server."""

    file: str
    records: int
