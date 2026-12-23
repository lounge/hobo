"""The `bindle` command: the client with a real microphone and speaker, or with WAV
files in their place for one turn without either."""

from __future__ import annotations

import argparse
import asyncio
import logging
import ssl
import sys
import wave

from .audio import SoundDeviceAudio, WavAudio
from .camera import open_camera
from .client import (
    Bindle,
    TurnedAway,
    encryption,
    in_the_clear_to_another_machine,
    unreachable,
)
from .config import load_config
from .wakeword import load, phrase


async def _run(args: argparse.Namespace) -> str | None:
    """Runs the bindle; returns what went wrong if a recording's turn failed."""
    cfg = load_config()
    if args.hobo:
        cfg.hobo_url = args.hobo
    if why := unreachable(cfg.hobo_url):
        # Tried as a lost link, it was tried every two seconds for ever.
        raise SystemExit(f"Hobo's address {cfg.hobo_url!r} (`hobo_url` under [bindle], or "
                         f"--hobo) can never be reached: {why}. It is to be "
                         "ws://127.0.0.1:8765 for Hobo on this machine, or "
                         "wss://hobo.local:8765, by its machine's name or address, for Hobo "
                         "on another.")
    if in_the_clear_to_another_machine(cfg.hobo_url):
        raise SystemExit(f"{cfg.hobo_url} would send the token unencrypted: Hobo on another "
                         "machine is reached over wss://, as in wss://hobo.local:8765")
    try:
        encryption(cfg)
    except (OSError, ssl.SSLError) as e:
        raise SystemExit(f"Hobo's certificate authority {cfg.ca} cannot be read ({e}): copy "
                         "Hobo's config/hobo-ca.pem into this machine's config folder, or set "
                         "`ca` under [bindle] to where it is.") from None
    # A setting or a recording that cannot be used is said so, and what to do: they were
    # a traceback.
    try:
        wake = load(cfg.wake_word, cfg.wake_threshold)
    except ValueError as e:
        raise SystemExit(f"`wake_word` under [bindle]: {e}") from None
    if args.wav_in:
        try:
            audio = WavAudio(args.wav_in, args.wav_out)
        except (OSError, EOFError, ValueError, wave.Error) as e:
            raise SystemExit(f"--wav-in {args.wav_in} cannot be played ({e}): it takes a "
                             "16 kHz mono 16-bit WAV, as `afconvert -f WAVE -d LEI16@16000 "
                             "-c 1 in.m4a command.wav` makes on a Mac") from None
        cfg.chime = False  # nobody listens for it, and --wav-out is the reply alone
    else:
        audio = SoundDeviceAudio(cfg.input_device, cfg.output_device,
                                 _echo_canceller() if cfg.echo_cancel else None)
    camera = open_camera(cfg.camera)
    if hasattr(camera, "allow"):
        camera.allow()  # here, on the main thread, where macOS can ask for permission
    bindle = Bindle(cfg, audio, wake, camera=camera)
    logging.getLogger("bindle").info('say "%s" (hobo: %s)', phrase(cfg.wake_word),
                                     cfg.hobo_url)
    task = asyncio.create_task(bindle.run())
    try:
        if args.wav_in:  # file mode: one turn, then stop
            return await one_turn(bindle, args.timeout)
        await task
    finally:
        task.cancel()
        audio.close()
    return None


def _echo_canceller():
    try:
        from .echo import EchoCanceller

        return EchoCanceller()
    except Exception as e:  # noqa: BLE001 - the bindle works without it
        logging.getLogger("bindle").warning(
            "no echo cancelling (%s): only the wake word can interrupt a reply", e)
        return None


async def one_turn(bindle: Bindle, timeout: float) -> str | None:
    """Wait for a running bindle's first turn; returns what went wrong, if anything."""
    try:
        await asyncio.wait_for(bindle.turn_done.wait(), timeout)
    except TimeoutError:
        if not bindle.ready.is_set():
            why = f" ({bindle.last_error})" if bindle.last_error else ""
            return f"timed out: no hobo took the bindle at {bindle.cfg.hobo_url}{why}"
        if not bindle.woke:
            return "timed out: the wake word in the recording was not heard"
        return "timed out: Hobo did not finish the turn"
    if not bindle.ready.is_set():
        return bindle.trouble  # turned away: there was no turn
    return bindle.trouble and f"the turn failed: {bindle.trouble}"


def main() -> None:
    p = argparse.ArgumentParser(description="Run the bindle.")
    p.add_argument("--hobo", help="Hobo's address, e.g. wss://192.168.0.20:8765")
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
    except TurnedAway as e:
        sys.exit(str(e))
    if problem:
        sys.exit(problem)
