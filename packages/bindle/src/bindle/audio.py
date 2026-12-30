"""Microphone and speaker access, plus a file-based stand-in for testing."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
import wave
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Protocol

from protocol import MIC_FRAME_SAMPLES, MIC_RATE

from .echo import STEP_SECONDS

log = logging.getLogger("bindle")

FRAME_BYTES = MIC_FRAME_SAMPLES * 2
FRAME_SECONDS = MIC_FRAME_SAMPLES / MIC_RATE
# drain() waits at most this much longer than the queued audio lasts, so a speaker that
# hangs cannot keep the bindle from listening again.
DRAIN_SPARE_SECONDS = 2.0
CLOSE_SECONDS = 1.0  # close() lets the player finish the chunk it is writing, no longer
# A speaker that failed is tried again once nothing has come for it this long: the rest of
# a reply it failed on comes faster than that, the next sound after it does not.
RETRY_SECONDS = 1.0
# A frame comes every 80 ms: none for this long is a microphone that has stopped, unplugged
# or its device gone, which its stream does not say. Left at that, the bindle was deaf.
MIC_QUIET_SECONDS = 2.0
# Of exact silence, which a microphone that works never gives, as its own noise is never
# nothing: one muted, or one macOS does not let this app use (its permission taken back),
# whose stream goes on sending zeros. Opened again, as the firmware opens its own
# (`sound.c`), and the log says what to do.
MIC_SILENT_SECONDS = 2.0
MIC_RETRY_SECONDS = 1.0  # between tries to open a microphone that has gone
# sounddevice's own names for starting PortAudio anew (`_list_devices`): private, so
# pyproject.toml keeps it below the next minor version, which may take them away.
RESTARTS_PORTAUDIO = ("_initialized", "_terminate", "_initialize")
# What a try to open the microphone fails with that is a bug, not a microphone that is not
# there: said with its traceback, also while the microphone is gone.
BUGS = (AttributeError, NameError, TypeError)


class Audio(Protocol):
    # The microphone audio is without the speaker's sound, so it is worth listening to
    # while a reply plays.
    cancels_echo: bool

    def frames(self) -> AsyncIterator[bytes]:
        """Microphone audio as 80 ms frames of 16 kHz 16-bit mono PCM."""

    def play(self, pcm: bytes, rate: int) -> None:
        """Queue audio for the speaker; returns at once."""

    async def drain(self) -> None:
        """Wait until everything queued has been played, or has been given up on."""

    def left(self) -> float:
        """Seconds of what was queued still to play, what is held while paused included."""

    def stop(self) -> None:
        """Fall silent at once: drop what is queued and what the speaker still holds."""

    def pause(self) -> None:
        """Fall silent but keep what is queued, and what is queued from now on."""

    def resume(self) -> None:
        """Play on after pause(), from where it stopped. Nothing if not paused."""

    def close(self) -> None:
        """Stop at once, leaving whatever is still queued unplayed."""


class _Drained:
    """Put in the playback queue by drain(): the player reaching it wakes that drain()."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.future = self.loop.create_future()

    def release(self) -> None:
        try:
            self.loop.call_soon_threadsafe(self._resolve)
        except RuntimeError:  # the event loop has closed, so nobody is waiting any more
            pass

    def _resolve(self) -> None:
        if not self.future.done():  # a drain() that gave up has cancelled it
            self.future.set_result(None)


class _Cut:
    """Put in the playback queue by stop(): the player drops what the speaker holds."""


class SoundDeviceAudio:
    def __init__(self, input_device=None, output_device=None, echo=None) -> None:
        self._in, self._out = input_device, output_device
        self._echo = echo  # an EchoCanceller, or None: also once it has failed
        self.cancels_echo = echo is not None
        self._dropping_echo = threading.Lock()  # so that its failure is said once
        # Held by the player while it has the speaker open: PortAudio started anew, to find
        # a microphone plugged in again (`_list_devices`), closes every stream it has.
        self._speaker_open = threading.Lock()
        self._lists_devices = True  # until sounddevice is found without the way to
        self._playback: queue.Queue = queue.Queue()
        # Seconds of audio put in, in all, and how many of them drain() has seen played or
        # dropped: what a drain() cut short was waiting for, the next one waits for too.
        self._put_seconds = 0.0
        self._done_seconds = 0.0
        self._go = threading.Event()  # cleared while paused: the player waits on it
        self._go.set()
        self._paused_at: float | None = None
        self._paused_seconds = 0.0  # in all, for a drain() that waits through a pause
        self._stops = 0  # counts stop(): what the player holds from before one is dropped
        # Seconds of what was put in that have been played or dropped: what is left is the
        # rest (`left`). Under a lock, as the player counts what it plays, and stop() what it
        # drops, each on a thread of its own.
        self._through_seconds = 0.0
        self._counting = threading.Lock()
        self._player = threading.Thread(target=self._play_loop, daemon=True)
        self._player.start()

    async def frames(self) -> AsyncGenerator[bytes, None]:
        """For as long as it is read: a microphone that stops, or is not there, is opened
        again until it is back, and the log says so once."""
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        # Each frame, and whether the microphone heard anything at all in it.
        frames: asyncio.Queue[tuple[bytes, bool]] = asyncio.Queue(maxsize=50)

        def put(heard: tuple[bytes, bool]) -> None:
            if not frames.full():  # if the consumer stalls, drop audio; never block capture
                frames.put_nowait(heard)

        def callback(indata, n, _time, status) -> None:
            data = bytes(indata)
            # Of the microphone's own, before echo cancelling, which may well quiet it.
            heard = data.count(0) < len(data)
            if echo := self._echo:
                # Here, on the microphone's own thread: the canceller needs each side
                # at the time it happens, not when the rest of the program gets to it.
                try:
                    data = echo.clean(data)
                except Exception as e:  # noqa: BLE001 - the audio as it is, then
                    self._drop_echo(e)
            loop.call_soon_threadsafe(put, (data, heard))

        gone = False  # the microphone has failed, and the log has said so
        bug = ""  # the last failure that was a bug, said once
        while True:
            try:
                if gone:
                    self._list_devices(sd)
                stream = _open_microphone(sd, self._in, callback)
            except Exception as e:  # not there yet, or a bug: tried again
                if isinstance(e, BUGS):
                    if repr(e) != bug:
                        log.exception("could not open the microphone, by a bug; trying "
                                      "again until it is there")
                        bug = repr(e)
                elif not gone:
                    log.warning("cannot open the microphone (%s): trying again until it is "
                                "there", e)
                gone = True
                await asyncio.sleep(MIC_RETRY_SECONDS)
                continue
            silent = 0.0  # seconds of exact silence in a row
            try:
                while True:
                    try:
                        async with asyncio.timeout(MIC_QUIET_SECONDS):
                            frame, heard = await frames.get()
                    except TimeoutError:
                        why = (f"the microphone has stopped: nothing has come from it for "
                               f"{MIC_QUIET_SECONDS:g} s")
                        break
                    silent = 0.0 if heard else silent + len(frame) / 2 / MIC_RATE
                    if silent >= MIC_SILENT_SECONDS:
                        why = (f"the microphone hears nothing at all, {MIC_SILENT_SECONDS:g} s "
                               "of exact silence: it is muted, or macOS does not let this app "
                               "use it (System Settings > Privacy & Security > Microphone)")
                        break
                    if gone and heard:  # one that sends silence is not back
                        log.info("the microphone is back")
                        gone = False
                    yield frame
            finally:
                _close_microphone(stream)
            if not gone:
                log.warning("%s; opening it again until it is back", why)
            gone = True

    def _list_devices(self, sd) -> None:
        """Start PortAudio anew, for it to list the devices again: it lists them only as it
        starts, so a microphone plugged in again since, or another made the default, is
        not found. sounddevice has no other way to do it than its own private names
        (`RESTARTS_PORTAUDIO`). One without them is said so once, and the microphone opened
        as PortAudio listed it before: found again if it comes back as it was. Tried
        without them, the bindle was deaf for good, and the log said nothing. Not while
        the speaker is open, whose stream this would close under the player: then at the
        next try."""
        if not self._lists_devices:
            return
        if missing := [name for name in RESTARTS_PORTAUDIO if not hasattr(sd, name)]:
            self._lists_devices = False
            log.warning("this sounddevice has no %s to list the devices again by: a "
                        "microphone is found only as it was when the bindle started",
                        ", ".join(missing))
            return
        if not self._speaker_open.acquire(blocking=False):
            return
        try:
            while sd._initialized:  # once for each time it was started
                sd._terminate()
            sd._initialize()
        finally:
            self._speaker_open.release()

    def _drop_echo(self, e: Exception) -> None:
        """Go on without echo cancelling, which has failed, as without the `livekit`
        package. Not the audio: what the microphone hears is still worth listening to for
        the wake word, and a reply the canceller failed on is still worth playing. Hobo is
        no longer sent what is heard over a reply (`cancels_echo`): it would hear itself."""
        with self._dropping_echo:
            if self._echo is None:
                return
            self._echo, self.cancels_echo = None, False
        log.warning("echo cancelling failed (%s): going on without it, so only the wake word "
                    "can interrupt a reply", e)

    def play(self, pcm: bytes, rate: int) -> None:
        with self._counting:
            self._put_seconds += len(pcm) / 2 / rate
        self._playback.put((pcm, rate))

    def left(self) -> float:
        with self._counting:
            # To the microsecond, as a board counts it: sums of pieces leave 1e-17 over.
            return max(0.0, round(self._put_seconds - self._through_seconds, 6))

    async def drain(self) -> None:
        drained = _Drained()
        self._playback.put(drained)
        put = self._put_seconds
        # Not from when the last drain() began: one cut short, as when the connection is
        # lost while a reply plays out, left all it waited for still to play, and the
        # next one gave up on the reply two seconds in.
        limit = put - self._done_seconds + DRAIN_SPARE_SECONDS
        paused = self._paused()
        # The player wakes a future, not a waiting thread, so that Ctrl-C ends the wait
        # at once instead of after the reply.
        while True:
            try:
                await asyncio.wait_for(asyncio.shield(drained.future), limit)
                self._done_seconds = max(self._done_seconds, put)
                return
            except TimeoutError:
                # Time spent paused is not time the speaker had to play in: wait that
                # much longer, and again if it was paused meanwhile.
                limit, paused = self._paused() - paused, self._paused()
                if limit <= 0:
                    break
        drained.future.cancel()
        log.warning("the speaker did not finish playing in time; going on without it")
        self._discard()

    def _paused(self) -> float:
        """Seconds spent paused so far, the pause it is in included."""
        now = 0.0 if self._paused_at is None else time.monotonic() - self._paused_at
        return self._paused_seconds + now

    def pause(self) -> None:
        if self._paused_at is None:
            self._paused_at = time.monotonic()
            # The player stops before its next piece. What the device holds, a fraction
            # of a second, plays out; cutting that too would lose it for resume().
            self._go.clear()

    def resume(self) -> None:
        if self._paused_at is not None:
            self._paused_seconds += time.monotonic() - self._paused_at
            self._paused_at = None
            self._go.set()

    def stop(self) -> None:
        with self._counting:
            self._stops += 1  # before the player is let go, so it drops what it holds
        self.resume()
        self._discard()
        self._playback.put(_Cut())

    def close(self) -> None:
        with self._counting:
            self._stops += 1
        self.resume()
        self._discard()
        self._playback.put(None)
        self._player.join(CLOSE_SECONDS)

    def _discard(self) -> None:
        """Drop all queued audio, waking any drain() waiting behind it."""
        self._done_seconds = self._put_seconds
        with self._counting:
            self._through_seconds = self._put_seconds
        while True:
            try:
                item = self._playback.get_nowait()
            except queue.Empty:
                return
            if isinstance(item, _Drained):
                item.release()

    def _count_through(self, stops: int, seconds: float) -> bool:
        """Count `seconds` as played or dropped, unless stop() has come since the player
        took them, which counted them already: False then."""
        with self._counting:
            if stops != self._stops:
                return False
            self._through_seconds += seconds
            return True

    def _play_loop(self) -> None:
        stream, stream_rate, broken = None, None, False
        while True:
            stops = self._stops
            try:
                # Not for ever: the chime goes with no drain() after it, and a chime the
                # speaker failed on lost the whole reply that followed.
                item = self._playback.get(timeout=RETRY_SECONDS if broken else None)
            except queue.Empty:
                broken = False
                continue
            if item is None:
                break
            if isinstance(item, _Drained):
                # Stopping returns once the device has played what it holds, so the
                # reply is really over when drain() wakes.
                self._shut_speaker(stream, play_out=True)
                stream, broken = None, False  # the next reply tries the speaker again
                item.release()
                continue
            if isinstance(item, _Cut):
                # Closing a running stream drops what it holds, where stopping it would
                # play that out first.
                self._shut_speaker(stream, play_out=False)
                stream, broken = None, False
                continue
            pcm, rate = item
            if broken:
                self._count_through(stops, len(pcm) / 2 / rate)
                continue  # the rest of a reply the speaker has already failed on
            played = 0  # bytes of it counted as played
            try:
                if stream is None or rate != stream_rate:
                    self._shut_speaker(stream, play_out=True)
                    stream = None  # in case opening the next one fails
                    stream, stream_rate = self._open_speaker(rate), rate
                    if echo := self._echo:
                        try:
                            echo.delay(float(stream.latency))
                        except Exception as e:  # noqa: BLE001 - the reply plays all the same
                            self._drop_echo(e)
                # In small steps: each is told to the canceller as it goes out, and a
                # pause takes hold between two of them.
                step = int(rate * STEP_SECONDS) * 2
                for i in range(0, len(pcm), step):
                    self._go.wait()
                    piece = pcm[i:i + step]
                    if not self._count_through(stops, len(piece) / 2 / rate):
                        break  # stopped while paused: the rest is not wanted
                    played += len(piece)
                    if echo := self._echo:
                        try:
                            echo.played(piece, rate)
                        except Exception as e:  # noqa: BLE001 - not the reply's failure
                            self._drop_echo(e)
                    stream.write(piece)
            except Exception as e:  # noqa: BLE001 - a broken speaker loses a reply, nothing more
                log.error("cannot play the reply: %s", e)
                self._shut_speaker(stream, play_out=False)
                stream, broken = None, True
                self._count_through(stops, (len(pcm) - played) / 2 / rate)  # it is lost
        self._shut_speaker(stream, play_out=False)

    def _open_speaker(self, rate: int):
        self._speaker_open.acquire()  # waits while PortAudio is started anew
        try:
            return _open(rate, self._out)
        except BaseException:
            self._speaker_open.release()
            raise

    def _shut_speaker(self, stream, play_out: bool) -> None:
        if stream is not None:
            _shut(stream, play_out)
            self._speaker_open.release()


def _open_microphone(sd, device, callback):
    stream = sd.RawInputStream(samplerate=MIC_RATE, channels=1, dtype="int16",
                               blocksize=MIC_FRAME_SAMPLES, device=device, callback=callback)
    try:
        stream.start()
    except BaseException:
        stream.close()
        raise
    return stream


def _close_microphone(stream) -> None:
    try:
        stream.close()  # what it still holds is dropped, as no one is listening
    except Exception as e:  # noqa: BLE001 - it is opened anew, or the program ends
        log.debug("cannot close the microphone: %s", e)


def _open(rate: int, device):
    # Imported here so that a missing PortAudio library fails a reply, not the player.
    import sounddevice as sd

    stream = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", device=device)
    try:
        stream.start()
    except BaseException:
        stream.close()
        raise
    return stream


def _shut(stream, play_out: bool) -> None:
    """Stop and close an output stream, if there is one."""
    if stream is None:
        return
    try:
        if play_out:
            stream.stop()  # returns once the device has played what it was given
        stream.close()  # a stream still running drops what it holds
    except Exception as e:  # noqa: BLE001 - the speaker is given up on either way
        log.error("cannot close the speaker: %s", e)


class WavAudio:
    """Plays a WAV file as if it were the microphone and records what would be spoken."""

    def __init__(self, wav_in: str, wav_out: str | None = None) -> None:
        with wave.open(wav_in, "rb") as w:
            rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            if (rate, channels, width) != (MIC_RATE, 1, 2):
                raise ValueError(f"it is {rate} Hz, {channels} channel(s), {width * 8}-bit")
            self._input = w.readframes(w.getnframes())
        self._wav_out = wav_out
        self.cancels_echo = False
        self._spoken = bytearray()
        self._rate = 24000

    async def frames(self) -> AsyncGenerator[bytes, None]:
        silence = b"\x00" * FRAME_BYTES
        position = 0
        while True:
            frame = self._input[position:position + FRAME_BYTES]
            position += FRAME_BYTES
            yield frame if len(frame) == FRAME_BYTES else silence
            await asyncio.sleep(FRAME_SECONDS)  # real-time pace, like a microphone

    def play(self, pcm: bytes, rate: int) -> None:
        self._spoken += pcm
        self._rate = rate

    async def drain(self) -> None:
        return

    def left(self) -> float:
        return 0.0  # a file is written at once

    def stop(self) -> None:
        return

    def pause(self) -> None:
        return  # a file is not talked over

    def resume(self) -> None:
        return

    def close(self) -> None:
        if self._wav_out:
            with wave.open(self._wav_out, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self._rate)
                w.writeframes(bytes(self._spoken))
