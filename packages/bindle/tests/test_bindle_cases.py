"""The protocol's turns (`protocol.cases`), as the Python bindle takes them. The firmware
runs the same ones under QEMU (`firmware/tests/test_firmware.py`)."""

import asyncio
import math

import pytest
from bindle_rig import QUIET, SPEECH, WAKE, Rig, greet, until
from protocol import Msg, encode
from protocol.cases import (
    CASES,
    PIECE_SECONDS,
    RATE,
    Becomes,
    Hobo,
    Sends,
    Shows,
    Speech,
    Wait,
    Wake,
    matches,
    resolved,
)


async def _take(case, rig, link):
    turns: list[int] = []
    seen = len(rig.bindle.states) - 1  # the state it is in, of those it came to

    async def sent(kind, fields):
        """The next message of `kind` the bindle sends with `fields`."""
        while True:
            item = await link.until(lambda item: isinstance(item, tuple) and item[0] is kind)
            if kind is Msg.WAKE:
                turns.append(item[1]["turn"])
            if matches(fields, item[1], turns):
                return

    for step in case.steps:
        if isinstance(step, Wake):
            rig.audio.say(WAKE, *[SPEECH] * 5)
            await sent(Msg.WAKE, step.fields)
        elif isinstance(step, Hobo):
            link.say(encode(step.kind, **resolved(step.fields, turns)))
        elif isinstance(step, Speech):
            pieces = math.ceil(step.seconds / PIECE_SECONDS - 1e-9)
            link.say(*[bytes(int(RATE * PIECE_SECONDS) * 2)] * pieces)
        elif isinstance(step, Becomes):
            seen += 1
            await until(lambda at=seen: len(rig.bindle.states) > at)
            assert rig.bindle.states[seen].value == step.state, (step, rig.bindle.states)
        elif isinstance(step, Sends):
            await sent(step.kind, step.fields)
        elif isinstance(step, Wait):
            await asyncio.sleep(step.seconds)
        elif not isinstance(step, Shows):  # the Python bindle has no lights
            raise TypeError(f"a step it cannot take: {step}")


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
async def test_a_turn_of_the_protocol(case, monkeypatch):
    monkeypatch.setattr("bindle.client.SETTLE_SECONDS", 0.01)
    done = asyncio.Event()

    async def hobo(link):
        await greet(link)
        await until(lambda: rig.bindle.state.value == "idle")
        await _take(case, rig, link)
        done.set()

    # Each piece of speech takes as long to play as it is, as on a board.
    rig = Rig([QUIET], [hobo], chunk_seconds=PIECE_SECONDS)
    rig.start()
    try:
        async with asyncio.timeout(10):
            await done.wait()
    finally:
        rig._raise_hobo_failure()
        await rig.stop()
