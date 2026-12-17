from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .audio import SoundDeviceAudio, WavAudio
from .client import Satellite
from .config import load_config
from .wakeword import WakeWord


async def _run(args: argparse.Namespace) -> str | None:
    """Runs the satellite; returns what went wrong if a recording's turn failed."""
    cfg = load_config()
    if args.brain:
        cfg.brain_url = args.brain
    wake = WakeWord(cfg.wake_word, cfg.wake_threshold)
    if args.wav_in:
        audio = WavAudio(args.wav_in, args.wav_out)
    else:
        audio = SoundDeviceAudio(cfg.input_device, cfg.output_device,
                                 _echo_canceller() if cfg.echo_cancel else None)
    satellite = Satellite(cfg, audio, wake)
    phrase = cfg.wake_word.replace("_", " ")
    logging.getLogger("satellite").info('say "%s" (brain: %s)', phrase, cfg.brain_url)
    task = asyncio.create_task(satellite.run())
    try:
        if args.wav_in:  # file mode: one turn, then stop
            return await one_turn(satellite, args.timeout)
        await task
    finally:
        task.cancel()
        audio.close()
    return None


def _echo_canceller():
    try:
        from .echo import EchoCanceller

        return EchoCanceller()
    except Exception as e:  # noqa: BLE001 - the satellite works without it
        logging.getLogger("satellite").warning(
            "no echo cancelling (%s): only the wake word can interrupt a reply", e)
        return None


async def one_turn(satellite: Satellite, timeout: float) -> str | None:
    """Wait for a running satellite's first turn; returns what went wrong, if anything."""
    try:
        await asyncio.wait_for(satellite.turn_done.wait(), timeout)
    except TimeoutError:
        if not satellite.ready.is_set():
            why = f" ({satellite.last_error})" if satellite.last_error else ""
            return f"timed out: no brain took the satellite at {satellite.cfg.brain_url}{why}"
        if not satellite.woke:
            return "timed out: the wake word in the recording was not heard"
        return "timed out: the brain did not finish the turn"
    return satellite.trouble and f"the turn failed: {satellite.trouble}"


def main() -> None:
    p = argparse.ArgumentParser(description="Run the satellite.")
    p.add_argument("--brain", help="brain address, e.g. ws://192.168.0.20:8765")
    p.add_argument("--wav-in", help="use this 16 kHz mono WAV instead of the microphone")
    p.add_argument("--wav-out", help="with --wav-in: write the spoken reply here")
    p.add_argument("--timeout", type=float, default=60, help="with --wav-in: seconds to wait")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        datefmt="%H:%M:%S")
    try:
        problem = asyncio.run(_run(args))
    except KeyboardInterrupt:
        sys.exit(0)
    if problem:
        sys.exit(problem)
