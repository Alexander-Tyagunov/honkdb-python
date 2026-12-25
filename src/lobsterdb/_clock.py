"""The two clocks of this computer."""

from __future__ import annotations

import time
from typing import NamedTuple


class Moment(NamedTuple):
    """The same moment on two clocks. The first one can stand still while the computer sleeps."""

    steady: float
    wall: float


def now() -> Moment:
    return Moment(time.monotonic(), time.time())


def passed(start: Moment) -> float:
    """Returns the seconds since then, on the clock that shows more."""
    here = now()
    return max(here.steady - start.steady, here.wall - start.wall)
