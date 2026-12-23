"""Hobo's tokens as both its doors check them, a bindle's hello (`server.Door`) and the
dashboard's login: compared in constant time, and a wrong one answered slowly and one at a
time from an address. Each had its own copy of this, and its own `WRONG_S`."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from collections.abc import AsyncIterator

# A wrong token is answered after this, and no other from that address looked at
# meanwhile: one at a time, and slowly. One given while another is tried is turned away at
# once, and not looked at, or tokens tried side by side would each be told at once whether
# they were right, and those waiting their turn be kept, each with what it sent, without end.
WRONG_S = 1.0


def same_token(given: object, token: str) -> bool:
    """Whether `given` is `token`, in a time that does not tell how much of it was right.
    False for no token at all, and for what is not text.

    Compared as bytes: compare_digest refuses text that is not plain ASCII. JSON can carry
    a lone surrogate, which plain UTF-8 cannot encode; it is just a wrong token."""
    if not token or not isinstance(given, str):
        return False
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"),
                               token.encode("utf-8", "surrogatepass"))


async def slowly() -> None:
    """Wait as a wrong token is answered: `WRONG_S`."""
    await asyncio.sleep(WRONG_S)


class Trying:
    """The addresses whose token is being looked at: `in` tells whether one is, to turn
    away what else comes from it meanwhile."""

    def __init__(self) -> None:
        self._addresses: set[str] = set()

    def __contains__(self, address: object) -> bool:
        return address in self._addresses

    @contextlib.asynccontextmanager
    async def held(self, address: str) -> AsyncIterator[None]:
        """Hold `address` for as long as its token is looked at."""
        self._addresses.add(address)
        try:
            yield
        finally:
            self._addresses.discard(address)
