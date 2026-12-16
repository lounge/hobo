from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .audio import SoundDeviceAudio, WavAudio
from .client import Satellite
from .config import load_config
from .wakeword import WakeWord


async def _run(args: argparse.Namespace) -> None:
    cfg = load_config()
    if args.brain:
        cfg.brain_url = args.brain
    wake = WakeWord(cfg.wake_word, cfg.wake_threshold)
    if args.wav_in:
        audio = WavAudio(args.wav_in, args.wav_out)
    else:
        audio = SoundDeviceAudio(cfg.input_device, cfg.output_device)
    satellite = Satellite(cfg, audio, wake)
    phrase = cfg.wake_word.replace("_", " ")
    logging.getLogger("satellite").info('say "%s" (brain: %s)', phrase, cfg.brain_url)
    task = asyncio.create_task(satellite.run())
    try:
        if args.wav_in:  # file mode: one turn, then stop
            await asyncio.wait_for(satellite.turn_done.wait(), args.timeout)
        else:
            await task
    finally:
        task.cancel()
        audio.close()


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
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        sys.exit(0)
    except TimeoutError:
        sys.exit("timed out: no complete turn (was the wake word in the recording heard?)")
