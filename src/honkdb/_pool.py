"""The connections of the client for programs without asyncio."""

from __future__ import annotations

import itertools
import queue
from collections import deque
from typing import TYPE_CHECKING, Any

from ._call import Call, is_foreign

if TYPE_CHECKING:
    from ._sync import _Connection

# A call that waits for a place looks again after this time, also when nobody tells it to.
LOOK = 0.05


class Pool:
    """The connections of one process.

    It has no lock. A function for a signal runs between two steps of the main thread, and can raise
    an error there, so a lock could stay locked for ever. Here, each step that changes a list is one
    call of a method in C, which such a function cannot divide.
    """

    def __init__(self, most: int) -> None:
        self._most = most
        # The first ones have a place, and the others wait.
        self._line: list[queue.SimpleQueue[None]] = []
        self.idle: deque[_Connection] = deque()

    def enter(self, place: queue.SimpleQueue[None], call: Call[Any]) -> bool:
        """Waits for a place. Returns ``False`` when the time is over."""
        self._line.append(place)
        while self._line.index(place) >= self._most:
            wait = min(call.left(), LOOK)
            if wait <= 0 or call.is_copied:
                return False
            try:
                place.get(timeout=wait)
            except queue.Empty as error:
                if is_foreign(error):
                    raise
        return True

    def leave(self, place: queue.SimpleQueue[None]) -> None:
        """Gives the place to the next one. A second call does nothing."""
        if place in self._line:
            self._line.remove(place)
            # At most one, and none when nobody waits. When an error comes before this line, the
            # next one still looks for itself.
            for following in itertools.islice(self._line, self._most - 1, self._most):
                following.put(None)

    def close_idle(self) -> None:
        while True:
            try:
                connection = self.idle.pop()
            except IndexError as error:
                if is_foreign(error):
                    raise
                return
            connection.close()
