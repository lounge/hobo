"""What the parts that reach the bindles need of each: the timers ring on them, the camera
looks through them, the intercom speaks on them (each one's `reach`, from `Engine`). A
`Session` is one; a test's stand-in need be no more than this. Each part had typed it as
`Session`, which says nothing of which of its 30 fields it may use."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol


class Bindle(Protocol):
    """A bindle connected now, as the parts that reach it see it."""

    room: str  # the room it is in, "" if it has not said
    camera: bool  # it has one, and sends a picture when asked

    @property
    def closed(self) -> bool:
        """It has gone, or come back under a newer connection: what is still to be said,
        its next connection says."""
        ...

    async def look(self) -> bytes:
        """A picture through its camera, taken now. Raises `LookError` without one."""
        ...

    async def announce(self, text: str, wanted: Callable[[], bool] = ...,
                       sound: str = "chime", failed: bool = False) -> bool:
        """Say `text` unasked, after `sound`, once the bindle is free (`Session.announce`).
        False if it could not, and was not to be tried again."""
        ...


# The bindles connected now, by id, as `Engine.sessions` keeps them: looked at again each
# time, so that one that came back under a newer connection is found there.
Bindles = Mapping[str, Bindle]
