"""One operation with its attempts: which errors there are, and when to try again."""

from __future__ import annotations

import contextlib
import os
import random
import re
import secrets
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Generic, Protocol, TypeVar

from . import _clock, _fork
from ._decode import check, request_id, server_error
from ._export import MAX_TIME, ExportAnswer, Rows
from ._http import CHECK_FAILED, Answer
from ._model import (
    AuthError,
    BusyError,
    ConfigError,
    ConnectionFailed,
    Hidden,
    HonkError,
    NoteExistsError,
    ProtocolError,
    RecordChangedError,
    RequestError,
    RequestTimeout,
    RolesCanUseError,
    ServerError,
    UnknownOutcomeError,
    inner,
)
from ._requests import Request
from ._settings import Limits, check_time

T = TypeVar("T")
E = TypeVar("E", bound=HonkError)

# The server closes an idle connection after 10 s.
IDLE_TIME = 5.0
_MAX_WAIT = 10.0
# The reason of an unknown outcome after an error that does not come from the call.
OUTSIDE = "error_in_program"
# With one of these codes, the contract promises that a write is not saved.
_NOT_SAVED = set(
    "invalid_request invalid_query invalid_input invalid_value unknown_name unauthorized forbidden "
    "not_allowed not_found record_not_found method_not_allowed request_timeout id_exists "
    "not_unique broken_link backup_running no_backup_dir cursor_expired key_reused record_changed "
    "roles_can_use note_exists request_too_large wrong_host required check_failed "
    "query_too_large query_timeout result_too_large write_too_large rate_limited busy disk_full "
    "same_name owner_only name_retired too_many_renames no_views already_used role_in_use "
    "wrong_signature no_content content_exists".split()
)
# An earlier try with the same key saved the write. Without a key, it says nothing clear.
SAVED = "saved_answer_unavailable"
# The other codes of the contract.
_OPEN = {"internal", SAVED}
# The text of the server can have data, so it does not go into the text of the error.
_NEW_CODE = (
    ". This client does not know the code, so the write can be saved. server_message() has the "
    "text of the server"
)
# For a look at the server, these errors mean "no".
NOT_UP = (BusyError, ConnectionFailed, RequestTimeout)


def _refusal(request: Request[Any], answer: Answer) -> HonkError:
    status = answer.status
    kind: type[HonkError] = ServerError
    detail = None
    code, message = server_error(answer)
    if status < 400:
        # Also the error for a redirect, which could take the token to another server.
        kind, code = ProtocolError, "redirect_refused" if 300 <= status < 400 else None
    elif status in (401, 403):
        kind = AuthError
        code = code or ("unauthorized" if status == 401 else None)
    elif status == 408:
        kind, code = RequestTimeout, code or "request_timeout"
    elif status in (429, 503):
        kind, code = BusyError, code or ("rate_limited" if status == 429 else None)
    elif (status, code) == (409, "record_changed"):
        kind = RecordChangedError
    elif (status, code) == (409, "roles_can_use"):
        kind = RolesCanUseError
        detail = (
            "nothing was saved. Roles of the database would see or write a new field, and a person "
            "decides that"
        )
    elif (status, code) == (409, "note_exists"):
        kind = NoteExistsError
        detail = "nothing was saved. Read the note with recall before you replace it"
    elif status < 500:
        kind = RequestError
    elif status == 507:
        code = code or "disk_full"
    return kind(
        code,
        operation=request.operation,
        status=status,
        detail=detail,
        request_id=request_id(answer),
        server=message,
    )


def is_of_this_api(answer: Answer) -> bool:
    """A code of another version of the API could have another meaning."""
    return answer.headers.get(b"honk-api-version") == b"1"


def _says_not_saved(answer: Answer) -> bool:
    """Is it an error of HonkDB that says that nothing was saved?

    A proxy between the client and the server can send the same status after the server saved the
    data, so the status alone is not sufficient. A code that this client does not know can mean
    anything.
    """
    code, _ = server_error(answer)
    if code not in _NOT_SAVED or not is_of_this_api(answer):
        return False
    is_refused = 400 <= answer.status < 500
    return is_refused or (answer.status, code) in ((503, "busy"), (507, "disk_full"))


def is_of_program(error: BaseException) -> bool:
    """Does the error come from a function of the program that runs after a signal?

    Such a function can raise any error, also one that looks like an error of the connection.
    Python gives it the frame that it interrupts, and no other function gets the frame of its
    caller.
    """
    frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
    for caller, frame in pairwise(frames):
        for value in list(frame.f_locals.values()):
            if value is caller or (type(value) is tuple and any(one is caller for one in value)):
                return True
    return False


def is_foreign(error: BaseException) -> bool:
    """Does the error come from outside of this call? An error of this package needs its mark."""
    return not error._is_inner if isinstance(error, HonkError) else is_of_program(error)


@dataclass(frozen=True, slots=True)
class Wait:
    """Tells the client to try again after this time."""

    seconds: float


class Closes(Protocol):
    """A connection."""

    def close(self) -> None: ...


class Call(Generic[T]):
    """One operation with all its attempts. It decides if there is another one."""

    def __init__(
        self, process: int, request: Request[T], timeout: float | None, limits: Limits
    ) -> None:
        self.process, self.request = process, request
        usual = limits.file_timeout if request.is_file else limits.timeout
        if request.is_export:
            usual = MAX_TIME
        self.time_limit = usual if timeout is None else check_time(timeout)
        self._start = _clock.now()
        self.end_time = time.monotonic() + self.time_limit
        self.was_sent = False
        # After an answer to another request, the next attempt opens a connection of its own.
        self.needs_new = False
        most = 1 if request.is_look else limits.retries
        self._retries = min(most, limits.retries) if request.can_retry else 0
        self._count = 0
        self._max_values = limits.max_values
        self._can_reuse = limits.reuse_connections
        self._value: T
        # The connection of an export, which the program reads to its end.
        self.kept: Closes | None = None
        # The error that this call decided on. Any other one comes from outside.
        self.verdict: HonkError | None = None
        self._left: BaseException | None = None

    @property
    def is_unknown(self) -> bool:
        """Did a write go out, so that only an answer can say if it is saved?"""
        return self.request.changes_data and self.was_sent

    @property
    def is_copied(self) -> bool:
        """Is this the copy of the process in which the call began?"""
        return os.getpid() != self.process

    def copied(self) -> HonkError | None:
        """Returns the error that ends the call in a copy of the process.

        The other process has the connection and goes on. With both, a write could go out twice.
        """
        if not self.is_copied:
            return None
        error = ConfigError(
            "other_process", operation=self.request.operation, detail=_fork.DETAIL
        )
        return self.end(self.unknown(error) if self.is_unknown else error)

    def end(self, error: E) -> E:
        """Makes this error the one that the call decided on."""
        self.verdict = error
        return error

    def leave(self, stop: BaseException) -> BaseException:
        """Returns the error for the caller. Each error of the call must go through this function.

        While a write is open, an error of this package from outside, such as one of another
        client, would say that nothing is saved. So the caller gets another error with this cause.
        """
        if self.kept is not None:
            # The rest of an answer is on it, so nobody can use it again.
            self.kept.close()
        if stop is self._left:
            return stop
        stop = stop.with_traceback(None)
        if isinstance(stop, HonkError):
            stop._is_inner = False
            if self.is_unknown and stop is not self.verdict:
                error = UnknownOutcomeError(operation=self.request.operation, detail=OUTSIDE)
                error.__cause__ = stop
                stop = error
        elif self.is_unknown:
            stop.add_note(f"{self.request.operation}: {UnknownOutcomeError.default_code}")
        self._left = stop
        return stop

    def left(self) -> float:
        return self.end_time - time.monotonic()

    def look(self) -> Request[int | None] | None:
        """Returns a request that must go out before the next attempt, or ``None``."""
        return None

    def looked(self, seconds: int | None) -> None:
        """Takes the answer to this request."""

    def not_looked(self, stop: BaseException, is_verdict: bool) -> BaseException | None:
        """Takes an error. Returns the one for the caller, or ``None``.

        ``is_verdict`` tells if the request decided on it, and that it is not one from outside.
        """
        return stop

    def secret(self, token: Hidden | None) -> Hidden | None:
        """Returns the lines of the head that no error and no variable shows."""
        return token

    def before_send(self) -> None:
        """Comes directly before the first byte goes out. An error stops the attempt."""
        if self.is_copied:
            raise OSError
        if self.is_late():
            is_edit = self.request.operation == "edit"
            detail = f"nothing was {'saved' if is_edit else 'sent'}"
            raise inner(RequestTimeout(detail=None if self.was_sent else detail))

    def is_late(self) -> bool:
        """Looks at both clocks. A computer that slept must not send an old request."""
        return _clock.passed(self._start) >= self.time_limit

    def answer(self, sink: Callable[[bytes], object] | None = None) -> Answer:
        # A new value for each attempt. Thus a late answer to the last one does not fit either.
        return self._answer(secrets.token_hex(16), sink)

    def _answer(self, check: str, sink: Callable[[bytes], object] | None) -> Answer:
        request = self.request
        if request.is_export:
            return ExportAnswer(request.max_answer, self._max_values, check)
        answer = Answer(request.max_answer, self._max_values, check, sink, request.is_file)
        answer.end_time = self.end_time
        return answer

    def steps(self, answer: Answer) -> Iterator[None]:
        """Checks a complete answer. Between two steps, the caller can do other work."""
        for _ in check(answer):
            answer.check_time()
            yield

    def has_key(self) -> bool:
        """Did the server get a key with which it knows this write again?"""
        return False

    def accept(self, answer: Answer) -> bool:
        """Reads the value of an answer that ``steps`` checked.

        It runs before another request can get the connection.

        Returns ``True`` if the answer is a usual one from HonkDB and the connection can have
        another request.
        """
        can_reuse = self._can_reuse and answer.can_reuse
        if answer.status != 200:
            # An answer with a repeated name raises here, also when the connection closes.
            code, _ = server_error(answer)
            return can_reuse and code is not None
        if not self.has_key():
            # The server repeats only the answer to a write with a key.
            answer.headers.pop(b"honk-replayed", None)
        self._value = self.request.decode(answer)
        return can_reuse

    def keeps(self, answer: Answer, connection: Closes) -> bool:
        """Does the program read more from the connection after this accepted answer?"""
        if answer.status != 200 or not isinstance(self._value, Rows):
            return False
        self._value.call, self.kept = self, connection
        return True

    def finish(self, answer: Answer) -> T | Wait:
        """Returns the value, or the time until the next attempt, or raises an error."""
        if answer.status == 200:
            return self._value
        error = _refusal(self.request, answer)
        if self.request.changes_data and not _says_not_saved(answer):
            code, _ = server_error(answer)
            is_new = code is not None and code not in _NOT_SAVED | _OPEN
            raise self.end(self.unknown(error, _NEW_CODE if is_new else ""))
        if answer.status not in (429, 503) or self.request.is_look:
            raise self.end(error)
        return self._wait(error, answer.headers.get(b"retry-after"))

    def known(self, source: Exception) -> HonkError:
        """Returns the error as one of this package, with the name of the operation."""
        if isinstance(source, HonkError):
            error = source
        elif not isinstance(source, OSError):
            # An answer that this package did not expect. After a write, the caller must also then
            # get an error that says that the data is perhaps saved.
            error = ProtocolError(detail="the answer is not readable")
        else:
            kind = RequestTimeout if isinstance(source, TimeoutError) else ConnectionFailed
            # The text of the system can have an address, so only the name of the error stays.
            error = kind(detail=type(source).__name__)
        error.operation = self.request.operation
        return error

    def failed(self, source: Exception) -> Wait:
        """Returns the time until the next attempt, or raises an error."""
        error = self.known(source)
        if self.is_unknown:
            raise self.end(self.unknown(error))
        if error.code == CHECK_FAILED and not self.needs_new:
            self.needs_new = True
            return self._wait(error, None)
        if not isinstance(error, ConnectionFailed) or error.code == "certificate_refused":
            raise self.end(error)
        if self.request.is_look:
            # The server can close an idle connection at any time. Thus only a request that went out
            # gets another attempt, and not one that found no server.
            if not self.was_sent:
                raise self.end(error)
            self.needs_new = True
        return self._wait(error, None)

    def stopped(self, source: BaseException) -> BaseException:
        """Returns the error for a program that reads an export. There is no other attempt.

        A second export would show another moment, so rows could be missing or come two times.
        """
        if isinstance(source, Exception) and not is_foreign(source):
            source = self.copied() or self.end(self.known(source))
        return self.leave(source)

    def unknown(self, error: HonkError, more: str = "") -> UnknownOutcomeError:
        return UnknownOutcomeError(
            operation=self.request.operation,
            status=error.status,
            detail=error.code + more,
            request_id=error.request_id,
            server=error.server_message(),
        )

    def _wait(self, error: HonkError, retry_after: bytes | None) -> Wait:
        if self._count >= self._retries:
            raise self.end(error)
        wait = random.uniform(0, 0.1 * 2**self._count)
        if retry_after is not None and re.fullmatch(rb"[0-9]{1,6}", retry_after):
            # All waiting clients get the same number, so each adds its own part.
            wait += int(retry_after)
        if wait > _MAX_WAIT or wait >= self.left():
            raise self.end(error)
        self._count += 1
        return Wait(wait)


@contextlib.contextmanager
def new_file(to: str | os.PathLike[str]) -> Iterator[Callable[[], Callable[[bytes], object]]]:
    """Makes a file that only this user can read, and removes it after an error.

    An existing file or link is an error. The value starts the file again for each attempt.
    """
    code = None
    process = os.getpid()
    try:
        # One time, so that the file that goes away after an error is this one.
        to = os.fspath(to)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        out = _fork.guard(os.fdopen(os.open(to, flags, 0o600), "wb"), process)
    except (OSError, TypeError, ValueError) as error:
        if is_foreign(error):
            raise
        code = "file_exists" if isinstance(error, FileExistsError) else "cannot_write"
    if code is not None:
        raise ConfigError(code, operation="download_file")

    def put(part: bytes) -> None:
        # Without this, a full disk here would look like a broken connection.
        is_full = False
        try:
            out.write(part)
        except OSError as error:
            if is_foreign(error):
                raise
            is_full = True
        if is_full:
            raise inner(ConfigError("cannot_write", operation="download_file"))

    def start() -> Callable[[bytes], object]:
        out.seek(0)
        out.truncate()
        return put

    try:
        with out:
            yield start
    except BaseException:
        # In a copy of the process, the file belongs to the other one.
        if os.getpid() == process:
            with contextlib.suppress(OSError):
                os.unlink(to)
        raise
