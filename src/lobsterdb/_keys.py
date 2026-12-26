"""The key of a write, with which the client can send the same write again after a lost answer."""

from __future__ import annotations

import random
import secrets
from collections.abc import Callable
from typing import TypeVar

from . import _clock, _requests
from ._call import SAVED, Call, Wait, is_foreign, is_of_this_api
from ._decode import request_id, server_error
from ._http import Answer
from ._model import (
    ConfigError,
    ConnectionFailed,
    Hidden,
    LobsterError,
    ProtocolError,
    SavedAnswerUnavailableError,
    UnknownOutcomeError,
)
from ._settings import Limits

T = TypeVar("T")

MAX_TRIES = 3
# The client asks the server again after this time.
_KEPT = 600.0


class Support:
    """What the server said about keys: for how many seconds it knows one, or ``None``."""

    def __init__(self) -> None:
        self._found: tuple[_clock.Moment, int | None] | None = None

    def put(self, seconds: int | None) -> None:
        self._found = _clock.now(), seconds

    def get(self) -> tuple[int | None] | None:
        """Returns the last answer in a tuple, or ``None`` when the client must ask."""
        found = self._found
        if found is None or _clock.passed(found[0]) >= _KEPT:
            return None
        if _clock.now().wall < found[0].wall:
            return None
        return (found[1],)


class KeyedWrite(Call[T]):
    """A write with a key, when the server knows keys.

    After a lost answer, the client sends the same bytes with the same key again. The server saves
    them one time.
    """

    def __init__(
        self,
        process: int,
        request: _requests.Request[T],
        timeout: float | None,
        limits: Limits,
        support: Support,
    ) -> None:
        super().__init__(process, request, timeout, limits)
        self._support = support
        self._first: _clock.Moment | None = None
        self._key: Hidden | None = None
        self._seconds: int | None = None
        # All random values exist before the first byte goes out.
        self._checks: list[str] = []
        self._tries = 0
        self._current: Answer | None = None
        self._lost: UnknownOutcomeError | None = None

    def look(self) -> _requests.Request[int | None] | None:
        kept = None if self._lost else self._support.get()
        if kept is None:
            return _requests.key_time(self.request.operation)
        self._use(kept[0])
        return None

    def looked(self, seconds: int | None) -> None:
        self._support.put(seconds)
        if self._lost is None:
            self._use(seconds)
        elif seconds is None or self._seconds is None:
            raise self.end(self._lost)
        else:
            self._seconds = min(seconds, self._seconds)

    def not_looked(self, stop: BaseException, is_verdict: bool) -> BaseException | None:
        if not is_verdict or not isinstance(stop, LobsterError):
            # Ctrl+C, a cancellation, an error of the program itself, or one of this call.
            return stop
        if self._lost is not None:
            return self.end(self._lost)
        if stop.status in (403, 404):
            # An answer without the value of the request gives an error without a status.
            self._support.put(None)
            return None
        return stop

    def _use(self, seconds: int | None) -> None:
        if seconds is None:
            return
        self._seconds = seconds
        try:
            self._checks = [secrets.token_hex(16) for _ in range(MAX_TRIES)]
            self._key = Hidden(b"Idempotency-Key: %s\r\n" % secrets.token_urlsafe(16).encode())
        except Exception as error:
            if is_foreign(error):
                raise
        if self._key is None:
            raise ConfigError(
                "no_random_values",
                operation=self.request.operation,
                detail="the system gave no random values, so nothing was sent",
            )

    def answer(self, sink: Callable[[bytes], object] | None = None) -> Answer:
        if self._key is None:
            self._current = super().answer(sink)
        else:
            self._current = self._answer(self._checks.pop(), sink)
        return self._current

    def secret(self, token: Hidden | None) -> Hidden | None:
        if self._key is None or token is None:
            return token
        return Hidden(token.reveal() + self._key.reveal())

    def is_late(self) -> bool:
        here = _clock.now()
        if self._first is None or self._seconds is None:
            self._first = here
            return super().is_late()
        is_old = _clock.passed(self._first) >= self._seconds / 2
        return is_old or here.wall < self._first.wall or super().is_late()

    def has_key(self) -> bool:
        return self._key is not None

    def finish(self, answer: Answer) -> T | Wait:
        saved = self._saved(answer)
        if saved is not None:
            raise self.end(saved)
        # Any other error of a later try says nothing about the first one.
        if self._lost is not None and answer.status != 200:
            raise self.end(self._lost)
        return super().finish(answer)

    def _saved(self, answer: Answer) -> SavedAnswerUnavailableError | None:
        """Does the server say that an earlier try saved the write? It knows it only by the key."""
        if self._key is None or answer.status != 409:
            return None
        code, message = server_error(answer)
        if code != SAVED or not is_of_this_api(answer):
            return None
        return SavedAnswerUnavailableError(
            operation=self.request.operation,
            status=answer.status,
            detail="the write is saved, but its answer cannot be shown. Do not send it again",
            request_id=request_id(answer),
            server=message,
        )

    def failed(self, source: Exception) -> Wait:
        if not self.was_sent:
            return super().failed(source)
        error = self.known(source)
        self._tries += 1
        if self._lost is None:
            self._lost = self.unknown(error)
        # Nobody expects another kind of error here, so it is no reason to send the write again.
        is_known = isinstance(source, LobsterError | OSError)
        can_repeat = self._key is not None and self._tries < MAX_TRIES and is_known
        if not can_repeat or not self._is_lost(error):
            raise self.end(self._lost)
        self.needs_new = True
        wait = random.uniform(0, 0.1 * 2**self._tries)
        if wait >= self.left():
            raise self.end(self._lost)
        return Wait(wait)

    def _is_lost(self, error: LobsterError) -> bool:
        """Is there no answer of the server? Any answer with the value of the request is one."""
        if isinstance(error, ConnectionFailed):
            return error.code != "certificate_refused"
        answer = self._current
        # The answer gets its status only after the look at the value.
        is_none = answer is None or answer.status == 0 or answer.is_cut
        return isinstance(error, ProtocolError) and is_none


def call_for(
    process: int,
    request: _requests.Request[T],
    timeout: float | None,
    limits: Limits,
    support: Support,
) -> Call[T]:
    if limits.write_keys and request.takes_key:
        return KeyedWrite(process, request, timeout, limits, support)
    return Call(process, request, timeout, limits)
