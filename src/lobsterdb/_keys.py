"""The key of a write, with which the client can send the same write again after a lost answer."""

from __future__ import annotations

import random
import secrets
import time
from collections.abc import Callable
from typing import NamedTuple, TypeVar

from . import _requests
from ._call import Call, Wait
from ._http import Answer
from ._model import (
    ConfigError,
    ConnectionFailed,
    Hidden,
    LobsterError,
    ProtocolError,
    RequestTimeout,
    UnknownOutcomeError,
)
from ._settings import Limits

T = TypeVar("T")

MAX_TRIES = 3
# The client asks the server again after this time.
_KEPT = 600.0


class Moment(NamedTuple):
    """The same moment on two clocks. The first one can stand still while the computer sleeps."""

    steady: float
    wall: float


def now() -> Moment:
    return Moment(time.monotonic(), time.time())


def is_over(start: Moment, limit: float) -> bool:
    """Is the time over on one of the two clocks?"""
    here = now()
    return max(here.steady - start.steady, here.wall - start.wall) >= limit


class Support:
    """What the server said about keys: for how many seconds it knows one, or ``None``."""

    def __init__(self) -> None:
        self._found: tuple[Moment, int | None] | None = None

    def put(self, seconds: int | None) -> None:
        self._found = now(), seconds

    def get(self) -> tuple[int | None] | None:
        """Returns the last answer in a tuple, or ``None`` when the client must ask."""
        found = self._found
        if found is None or is_over(found[0], _KEPT) or now().wall < found[0].wall:
            return None
        return (found[1],)


class KeyedWrite(Call[T]):
    """A write with a key, when the server knows keys.

    After a lost answer, the client sends the same bytes with the same key again. The server saves
    them one time.
    """

    def __init__(
        self,
        request: _requests.Request[T],
        timeout: float | None,
        limits: Limits,
        support: Support,
    ) -> None:
        super().__init__(request, timeout, limits)
        self._support = support
        self._start = now()
        self._first: Moment | None = None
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
            raise self._lost
        else:
            self._seconds = min(seconds, self._seconds)

    def not_looked(self, stop: BaseException) -> BaseException | None:
        if not isinstance(stop, Exception):
            return stop.with_traceback(None)
        if self._lost is not None:
            return self._lost.with_traceback(None)
        if isinstance(stop, LobsterError) and stop.status in (403, 404):
            # An answer without the value of the request gives an error without a status.
            self._support.put(None)
            return None
        return stop.with_traceback(None)

    def _use(self, seconds: int | None) -> None:
        if seconds is None:
            return
        self._seconds = seconds
        try:
            self._key = Hidden(b"Idempotency-Key: %s\r\n" % secrets.token_urlsafe(16).encode())
            self._checks = [secrets.token_hex(16) for _ in range(MAX_TRIES)]
        except Exception:
            self._key = None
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

    def before_send(self) -> None:
        """Looks at both clocks. A computer that slept must not send an old write."""
        is_late = is_over(self._start, self.time_limit)
        here = now()
        if self._first is not None and self._seconds is not None:
            is_late = is_late or is_over(self._first, self._seconds / 2)
            is_late = is_late or here.wall < self._first.wall
        if is_late:
            is_edit = self.request.operation == "edit"
            raise RequestTimeout(detail=f"nothing was {'saved' if is_edit else 'sent'}")
        if self._first is None:
            self._first = here

    def finish(self, answer: Answer) -> T | Wait:
        # An error of a later try says nothing about the first one.
        if self._lost is not None and answer.status != 200:
            raise self._lost
        return super().finish(answer)

    def failed(self, source: Exception) -> Wait:
        if not self.was_sent:
            return super().failed(source)
        error = self.known(source)
        self._tries += 1
        if self._lost is None:
            self._lost = self.unknown(error)
        # Another kind of error can come from the program itself, for example from its function for
        # a signal. The caller then stopped the write.
        is_known = isinstance(source, LobsterError | OSError)
        can_repeat = self._key is not None and self._tries < MAX_TRIES and is_known
        if not can_repeat or not self._is_lost(error):
            raise self._lost
        self.needs_new = True
        wait = random.uniform(0, 0.1 * 2**self._tries)
        if wait >= self.left():
            raise self._lost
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
    request: _requests.Request[T], timeout: float | None, limits: Limits, support: Support
) -> Call[T]:
    if limits.write_keys and request.takes_key:
        return KeyedWrite(request, timeout, limits, support)
    return Call(request, timeout, limits)
