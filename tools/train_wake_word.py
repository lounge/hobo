# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "numpy", "scipy", "soundfile", "pyarrow", "onnx", "onnxruntime", "openwakeword",
#     "piper-tts", "kokoro-onnx", "torch", "huggingface_hub",
# ]
# ///
# What this script needs is listed above and installed by `uv run` in a place of its
# own, not in the workspace's .venv, where an editor looks for it.
# pyright: reportMissingImports=false
"""Train an openWakeWord model for a wake phrase from synthetic speech.

    uv run tools/train_wake_word.py all --recordings me.m4a

The steps, each also a command of its own: `fetch` (about 28 GB into the work
directory), `synth`, `features`, `train`, `test`. The recipe is openWakeWord's:
the phrase spoken by many synthetic voices, in rooms and over noise, against
2000 hours of other speech and music, people reading aloud, and phrases that
sound like it. `test` plays the finished model voices, a recording and hours of
talk that had no part in making it, as the bindle would hear them.

A step whose output is there, made with the same settings, is not done again;
with other settings it is, and so is what was made from it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from multiprocessing import Pool
from pathlib import Path
from typing import BinaryIO

import numpy as np

SR = 16000
FRAME = 1280  # 80 ms, what the bindle gives the model at a time
WINDOW = 2 * SR  # what the model sees: 16 embeddings
HF = "https://huggingface.co"
ACAV = f"{HF}/datasets/davidscripka/openwakeword_features/resolve/main"
VOICES = [  # piper voices: (language/name/quality, clips per speaker)
    ("en_US/libritts_r/medium", 26), ("en_US/libritts/high", 8), ("en_GB/vctk/medium", 40),
    ("en_US/l2arctic/medium", 100), ("en_US/arctic/medium", 60), ("en_GB/aru/medium", 60),
    ("en_GB/semaine/medium", 100), ("en_GB/alba/medium", 300),
    ("en_GB/northern_english_male/medium", 300), ("en_US/ryan/high", 300),
    ("en_US/lessac/medium", 300), ("en_GB/cori/high", 300),
]
KOKORO_PER_VOICE = 24
SAY_VOICES = ["Daniel", "Eddy", "Flo", "Fred", "Karen", "Kathy", "Moira", "Ralph", "Reed",
              "Rishi", "Rocko", "Samantha", "Sandy", "Shelley", "Tara", "Tessa", "Junior",
              "Grandma", "Grandpa", "Aman"]

# Said in the same voices as the phrase, these teach the model what is not it.
SOUNDALIKES = """hey|hobo|hey ho|hey hope|hey bobo|hey homo|a hobo|the hobo|hello
hey hello|hey oboe|hey robo|hey robot|hey hero|hey holo|halo|hey halo|hey bo|hey boho|hey mobile
hey global|hey toto|hey photo|hey logo|hey yo-yo|hey jarvis|hey google|hey siri|alexa|hey over
hey hold on|hey homer|hey hobbit|hey hopper|hey popo|they hope so|hey how about|hey whoa
hey no no|hey oh no|hey go go|hey so so|a hippo|hey hippo|heigh-ho|say hello|they both go
he hopes so|hay bale|may oboe|ho ho ho|hey you|oh no|hey hobby|hey hopeful|hey nobody
hey hokey|hey cocoa|hey coco|hey dodo|hey mojo|hey polo|hey solo|hey rodeo|hey hotel
hey home|hey homie|hey holder|hey over there|hey both|hey bobby|hey hubby|hey habit
hey opal|hey open|a hopeful|oh boy|hey boy|hey hoe|hey hoping
hey holy|hey hula|hey hollow|hey harbor|hey rainbow|hey elbow|hey turbo|hey jumbo|hey limbo
okay|okay google|hey there|hey buddy|hey mister|hey honey|hey baby|hey everybody
may hold both|way to go|hey ho let's go|oh hello|oh hey|hey what|hey wait""".replace(
    "\n", "|").split("|")
SENTENCES = """turn on the kitchen lights|turn off the lights in the bedroom|play some music
what is the weather tomorrow|set the volume to thirty|stop|never mind|thank you|okay thanks
what time is it|dim the living room to fifty percent|skip this song|pause the music
I think we should go home now|did you see the game last night|no I meant the other one
could you pass me the salt please|the meeting has been moved to Thursday|what's for dinner
she said it would rain later today|I'll be there in ten minutes|that sounds good to me
how was your day|let me know when you are ready|we need to buy milk and bread
the quick brown fox jumps over the lazy dog|tell me the news|make it warmer in here
he hoped the boat would hold|nobody knows where the old road goes|go home and hold the phone
I don't know what you mean|can you hear me|one two three four five|good morning everybody
it was a cold and rainy night|they wanted to know how it works|play the next episode
open the door|close the window|where did you put my keys|a hobo walked along the railroad
remember that the bins go out on Tuesday|activate rude mode|what is playing right now
turn it up a little|group the kitchen with the living room|who was Marie Curie""".replace(
    "\n", "|").split("|")


REFRACTORY = 25  # frames, 2 s: after waking, the bindle listens for nothing else that long
HELD_OUT_SECONDS = 10  # the held-out talk is heard in pieces this long


# ---------------------------------------------------------------- what is made already

# The names without a leading underscore that are not steps (`stamps`, `stamp`, `digest`,
# `load_clips`, `loaded`, `sound_of`, `rooms_of`, `in_a_room`...) are also
# train_micro_wake_word.py's, which trains on the same clips, rooms and noise.

def stamps(work: Path) -> dict:
    record = work / "made.json"
    return json.loads(record.read_text()) if record.exists() else {}


def stamp(work: Path, name: str, how: dict) -> None:
    (work / "made.json").write_text(json.dumps({**stamps(work), name: how}, indent=1))


def _made(work: Path, name: str, how: dict, make: Callable[[BinaryIO], None]) -> None:
    """Has `make` write the file `name`, unless it is there and was made this way.
    `how` is what its content depends on. A file half written is never taken for one."""
    path = work / name
    if path.exists() and stamps(work).get(name) == how:
        return
    part = work / f"{name}.part"
    with part.open("wb") as f:
        make(f)
    part.rename(path)
    stamp(work, name, how)
    print("made", name, flush=True)


def digest(*what: object) -> str:
    return hashlib.md5(json.dumps(what, default=str).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- fetch

def fetch(cfg: argparse.Namespace) -> None:
    work = cfg.work

    def get(url: str, to: Path) -> None:
        if not to.exists():
            print("fetching", to.name, flush=True)
            to.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["curl", "-sfL", "-o", f"{to}.part", url], check=True)
            Path(f"{to}.part").rename(to)

    get(f"{ACAV}/openwakeword_features_ACAV100M_2000_hrs_16bit.npy", work / "acav.npy")
    get(f"{ACAV}/validation_set_features.npy", work / "val.npy")
    for voice, _ in VOICES:
        name = "-".join(voice.split("/"))
        for ext in ("onnx", "onnx.json"):
            get(f"{HF}/rhasspy/piper-voices/resolve/main/en/{voice}/{name}.{ext}",
                work / "voices" / f"{name}.{ext}")
    for i in range(3):  # AudioSet, 83 minutes each: background sound
        get(f"{HF}/datasets/agkphysics/AudioSet/resolve/main/data/bal_train/{i:02}.parquet",
            work / f"as{i:02}.parquet")
    libri = f"{HF}/datasets/openslr/librispeech_asr/resolve/main"
    for i in range(14):  # LibriSpeech, 100 hours of people reading aloud
        get(f"{libri}/clean/train.100/{i:04}.parquet", work / "libri" / f"{i:04}.parquet")
    for i, part in enumerate(("clean", "other")):  # and 10 hours of other readers, for the test
        get(f"{libri}/{part}/validation/0000.parquet", work / "libri-test" / f"{i:04}.parquet")
    if "rir" not in stamps(work):  # a folder: there only in part if a download was cut short
        from huggingface_hub import snapshot_download
        snapshot_download("davidscripka/MIT_environmental_impulse_responses",
                          repo_type="dataset", local_dir=work / "rir")
        stamp(work, "rir", {})
    from openwakeword.utils import download_models
    download_models(["none of its own"])  # only the two feature models every wake word needs


# ---------------------------------------------------------------- synth

def _resample(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return x
    from scipy.signal import resample_poly
    g = np.gcd(SR, sr)
    return resample_poly(x, SR // g, sr // g)


def _trim(x: np.ndarray) -> np.ndarray:
    """A float clip without the silence around it, as 16-bit samples."""
    x = x.astype(np.float32)
    peak = float(np.abs(x).max()) if len(x) else 0.0
    if peak == 0:
        return np.zeros(0, np.int16)
    loud = np.flatnonzero(np.abs(x) > 0.02 * peak)
    x = x[max(loud[0] - 320, 0):loud[-1] + 320] / peak * 0.9
    return (x * 32767).astype(np.int16)


def _held_out(speaker: str) -> bool:
    """One speaker in ten is kept for the test, the same ones in every voice."""
    return hashlib.md5(speaker.lstrip("p").encode()).digest()[0] % 10 == 0


_voice_cache: dict = {}


def _piper(job: tuple) -> list[np.ndarray]:
    path, items = job
    from piper_tts import PiperVoice, SynthesisConfig
    if path not in _voice_cache:
        _voice_cache.clear()
        import onnxruntime as ort
        _voice_cache[path] = PiperVoice.load(path)
        one = ort.SessionOptions()  # one thread each: the processes are the parallelism
        one.intra_op_num_threads = 1
        _voice_cache[path].session = ort.InferenceSession(
            path, one, providers=["CPUExecutionProvider"])
    voice = _voice_cache[path]
    out = []
    for speaker, text, length, noise, noise_w in items:
        how = SynthesisConfig(speaker_id=speaker, length_scale=length, noise_scale=noise,
                              noise_w_scale=noise_w)
        audio = np.concatenate([c.audio_int16_array for c in voice.synthesize(text, how)])
        out.append(_trim(_resample(audio / 32768, voice.config.sample_rate)))
    return out


def _kokoro(job: tuple) -> list[np.ndarray]:
    models, items = job
    from kokoro_onnx import Kokoro
    if "kokoro" not in _voice_cache:
        _voice_cache["kokoro"] = Kokoro(f"{models}/kokoro-v1.0.onnx", f"{models}/voices-v1.0.bin")
    out = []
    for voice, text, speed in items:
        audio, sr = _voice_cache["kokoro"].create(
            text, voice=voice, speed=speed, lang="en-gb" if voice[0] == "b" else "en-us")
        out.append(_trim(_resample(audio, sr)))
    return out


def _say(texts: list[str], rng: np.random.Generator) -> list[np.ndarray]:
    """macOS's own voices: a synthesiser the model never trained on."""
    import soundfile as sf
    out = []
    have = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=False).stdout
    with tempfile.TemporaryDirectory() as d:
        for voice in SAY_VOICES:
            if f"{voice} " not in have:
                continue
            for rate in (150, 185, 220):
                text = texts[rng.integers(len(texts))]
                f = f"{d}/a.wav"
                done = subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", f,
                                       "--data-format=LEI16@16000", text], capture_output=True,
                                      check=False)
                if done.returncode:  # some voices cannot be used from every terminal
                    break
                out.append(_trim(sf.read(f, dtype="float32")[0]))
    return out


def _variants(phrase: str) -> list[str]:
    first, _, rest = phrase.partition(" ")
    return [phrase, f"{phrase}.", f"{phrase}!", f"{phrase}?", f"{first}, {rest}",
            f"{first}, {rest}!", f"{first} {rest},", f"{first}... {rest}"]


def _save(f: BinaryIO, clips: list[np.ndarray]) -> None:
    clips = [c for c in clips if SR // 5 < len(c)]
    np.savez(f, audio=np.concatenate(clips), ends=np.cumsum([len(c) for c in clips]))


def load_clips(path: Path) -> list[np.ndarray]:
    """The clips of a set. Now and then a voice runs on for seconds; those are left
    out, and so is the phrase said too slowly to fit in what the model sees."""
    z = np.load(path)
    longest = (1.9 if "adv" not in path.name else 6) * SR
    return [c for c in np.split(z["audio"], z["ends"][:-1]) if len(c) <= longest]


def synth(cfg: argparse.Namespace) -> None:
    work = cfg.work
    other = cfg.soundalikes * 3 + SENTENCES  # mostly the soundalikes
    kokoro = (cfg.kokoro / "kokoro-v1.0.onnx").exists()
    with Pool(cfg.procs) as pool:
        for name, texts, test in (("pos_train", _variants(cfg.phrase), False),
                                  ("pos_test", _variants(cfg.phrase), True),
                                  ("adv_train", other, False), ("adv_test", other, True)):
            def clips(f: BinaryIO, name=name, texts=texts, test=test) -> None:
                rng = np.random.default_rng(int(digest(name), 16))
                jobs = []
                for voice, per_speaker in VOICES:
                    path = work / "voices" / ("-".join(voice.split("/")) + ".onnx")
                    speakers = json.loads(Path(f"{path}.json").read_text()).get("speaker_id_map")
                    if not speakers:  # one speaker: train only, there is nobody to hold out
                        ids = [] if test else [None]
                    else:
                        ids = [i for s, i in speakers.items() if _held_out(s) == test]
                    n = max(int(per_speaker * cfg.scale), 1)
                    items = [(i, texts[rng.integers(len(texts))], rng.uniform(0.7, 1.4),
                              rng.uniform(0.3, 1.0), rng.uniform(0.5, 1.2))
                             for i in ids for _ in range(n)]
                    jobs += [(str(path), items[k:k + 100]) for k in range(0, len(items), 100)]
                got = [c for part in pool.imap_unordered(_piper, jobs) for c in part]
                if test and sys.platform == "darwin":
                    got += _say(texts, rng)
                elif not test and kokoro:
                    voices = [v for v in np.load(cfg.kokoro / "voices-v1.0.bin").files
                              if v[0] in "ab"]
                    items = [(v, texts[rng.integers(len(texts))], rng.uniform(0.8, 1.3))
                             for v in voices
                             for _ in range(max(int(KOKORO_PER_VOICE * cfg.scale), 1))]
                    jobs = [(str(cfg.kokoro), items[k:k + 24]) for k in range(0, len(items), 24)]
                    with Pool(min(cfg.procs, 6)) as few:  # each loads a 300 MB model
                        got += [c for part in few.imap_unordered(_kokoro, jobs) for c in part]
                _save(f, got)

            _made(work, f"{name}.npz", {"texts": digest(texts), "scale": cfg.scale,
                                        "voices": digest(VOICES, not test and kokoro)}, clips)


# ---------------------------------------------------------------- noise and rooms

def pools(work: Path) -> None:
    """The downloaded sound, each kind as one long stretch of samples."""
    import pyarrow.parquet as pq
    import soundfile as sf

    def joined(f: BinaryIO, files: list[str]) -> None:
        parts = []
        for name in files:
            table = pq.ParquetFile(work / f"{name}.parquet")
            for batch in table.iter_batches(batch_size=50, columns=["audio"]):
                for row in batch.column("audio").to_pylist():
                    x, sr = sf.read(io.BytesIO(row["bytes"]), dtype="float32", always_2d=True)
                    x = _resample(x.mean(axis=1), sr)
                    parts.append((np.clip(x, -1, 1) * 32767).astype(np.int16))
        np.save(f, np.concatenate(parts))

    for name, files in (("noise_train", ["as00", "as01"]), ("noise_test", ["as02"]),
                        ("speech", [f"libri/{i:04}" for i in range(14)]),
                        ("speech_test", ["libri-test/0000", "libri-test/0001"])):
        _made(work, f"{name}.npy", {"from": files}, lambda f, files=files: joined(f, files))


loaded: dict = {}  # in each process: the sound and the models it has loaded


def sound_of(work: str, name: str) -> np.ndarray:
    if name not in loaded:
        loaded[name] = np.load(Path(work, f"{name}.npy"), mmap_mode="r")
    return loaded[name]


def rooms_of(work: str) -> list[np.ndarray]:
    """Impulse responses: how a clap sounds in each of some hundred rooms."""
    if "rooms" not in loaded:
        import soundfile as sf
        rooms = []
        for f in sorted(Path(work, "rir", "16khz").glob("*.wav")):
            r = sf.read(f, dtype="float32", always_2d=True)[0][:, 0]
            r = r[int(np.argmax(np.abs(r))):][:SR]  # from the direct sound on
            rooms.append(r / np.sqrt((r ** 2).sum()))
        if not rooms:
            raise SystemExit(f"no rooms in {work}/rir: remove it and run fetch again")
        loaded["rooms"] = rooms
    return loaded["rooms"]


def _embedder():
    if "embedder" not in loaded:
        from openwakeword.utils import AudioFeatures
        loaded["embedder"] = AudioFeatures(inference_framework="onnx")
    return loaded["embedder"]


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt((x ** 2).mean()) + 1e-9)


def in_a_room(clip: np.ndarray | None, rng: np.random.Generator, background: np.ndarray,
              rooms: list[np.ndarray], length: int, end: int,
              lead: np.ndarray | None = None) -> np.ndarray:
    """`length` samples of what a microphone might hear: `clip` said in one of `rooms`
    over a stretch of `background`, its last word ending at sample `end`, with `lead`
    being someone who talks before it. Without a clip, the background alone."""
    from scipy.signal import fftconvolve
    out = np.zeros(length, np.float32)
    level = 10 ** (rng.uniform(-36, -14) / 20)
    room = rooms[rng.integers(len(rooms))] if rng.random() < 0.5 else None
    ring = SR // 8 if room is not None else 0  # what is kept of the room after the last word

    def put(x: np.ndarray, end: int, gain: float) -> int:
        x = x.astype(np.float32) / 32768
        if room is not None:
            x = fftconvolve(x, np.pad(room, (0, max(ring + 1 - len(room), 0))))[:len(x) + ring]
        x = x[-end:] * (gain / _rms(x))
        outside = max(end - length, 0)  # the ring may fall past the end
        out[end - len(x):end - outside] += x[:len(x) - outside]
        return end - len(x)

    start = put(clip, end + ring, level) if clip is not None else 0
    if lead is not None and start > SR // 2:
        put(lead, start - int(rng.integers(SR // 10, SR // 2)), level * rng.uniform(0.5, 1.2))
    if rng.random() < 0.85:
        at = int(rng.integers(len(background) - length))
        sound = np.asarray(background[at:at + length], np.float32) / 32768
        out += sound * (level / _rms(sound) / 10 ** (rng.uniform(0, 25) / 20))
    else:
        out += rng.normal(0, level * 10 ** (-rng.uniform(30, 50) / 20), length)
    return (np.clip(out, -1, 1) * 32767).astype(np.int16)


def recordings(cfg: argparse.Namespace) -> None:
    """Someone saying the phrase over and over, cut at the pauses into clips: most
    to train on, every fifth to test with."""
    import soundfile as sf
    takes: list[np.ndarray] = []

    def cut() -> list[np.ndarray]:
        if takes:
            return takes
        for f in cfg.recordings:
            with tempfile.TemporaryDirectory() as d:
                if f.suffix != ".wav":  # macOS's own converter reads what a phone records
                    wav = Path(d, "a.wav")
                    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
                                    f, wav], check=True)
                    f = wav
                x, sr = sf.read(f, dtype="float32", always_2d=True)
            x = _resample(x.mean(axis=1), sr)
            level = 20 * np.log10(
                np.sqrt(np.convolve(x ** 2, np.ones(400) / 400, "same")[::160]) + 1e-9)
            loud = level > max(np.percentile(level, 20) + 12, level.max() - 35)
            edges = np.flatnonzero(np.diff(np.concatenate([[0], loud, [0]])))
            starts, ends = list(edges[::2]), list(edges[1::2])
            for i in range(len(starts) - 1, 0, -1):  # a pause under 300 ms is inside the phrase
                if starts[i] - ends[i - 1] < 30:
                    ends[i - 1] = ends.pop(i)
                    starts.pop(i)
            takes.extend(_trim(x[max(a * 160 - 1600, 0):b * 160 + 1600])
                         for a, b in zip(starts, ends, strict=False)  # a start unended
                         if 30 <= b - a <= 150)  # 0.3 to 1.5 s: not a click, not a sentence
        if len(takes) < 10:
            raise SystemExit(f"only {len(takes)} takes of the phrase found in the recordings: "
                             "say it at least ten times, with a pause after each")
        return takes

    how = {"recordings": [[f.name, f.stat().st_size] for f in cfg.recordings]}
    _made(cfg.work, "own_test.npz", how, lambda f: _save(f, cut()[::5]))
    _made(cfg.work, "own_train.npz", how,
          lambda f: _save(f, [c for i, c in enumerate(cut()) if i % 5]))


def _windows(job: tuple) -> np.ndarray:
    """What the model would see of each clip: the clip ending as the window does."""
    work, background, seed, clips, leads = job
    rng = np.random.default_rng(seed)
    if leads is None:  # recordings of one person: said faster and slower, higher and lower
        from scipy.signal import resample
        clips = [np.asarray(resample(c, int(len(c) * rng.uniform(0.8, 1.25)))).astype(np.int16)
                 for c in clips]
        leads = [None] * len(clips)
    audio = np.stack([
        in_a_room(c, rng, sound_of(work, background), rooms_of(work), WINDOW,
                  WINDOW - int(rng.integers(0, SR // 5)), lead if rng.random() < 0.3 else None)
        for c, lead in zip(clips, leads, strict=False)])  # leads may be fewer
    return _embedder().embed_clips(audio, batch_size=len(audio)).astype(np.float16)


def _speech_windows(job: tuple) -> np.ndarray:
    """Windows of people reading, cut anywhere, and a few with nobody talking at all."""
    work, seed, count = job
    rng = np.random.default_rng(seed)
    speech = sound_of(work, "speech")
    clips = []
    for _ in range(count):
        at, length = int(rng.integers(len(speech) - 3 * SR)), int(rng.uniform(0.5, 2.5) * SR)
        clips.append(np.asarray(speech[at:at + length]) if rng.random() < 0.9 else None)
    return _windows((work, "noise_train", seed, clips, [None] * count))


def _stretches(job: tuple) -> np.ndarray:
    """Sound as it is, in pieces of ten seconds, as the embeddings the model is given."""
    work, name, first, count = job
    piece = HELD_OUT_SECONDS * SR
    sound = sound_of(work, name)
    audio = np.stack([sound[k * piece:(k + 1) * piece] for k in range(first, first + count)])
    return _embedder().embed_clips(audio, batch_size=32).astype(np.float16)


def features(cfg: argparse.Namespace) -> None:
    work = cfg.work
    pools(work)
    if cfg.recordings:
        recordings(cfg)
    made = stamps(work)
    with Pool(cfg.procs) as pool:
        def speech(f: BinaryIO) -> None:
            rng = np.random.default_rng(1)
            jobs = [(str(work), int(rng.integers(1 << 31)), 256)
                    for _ in range(cfg.speech_windows // 256)]
            np.save(f, np.concatenate(pool.map(_speech_windows, jobs)))

        _made(work, "speech_train_features.npy", {"windows": cfg.speech_windows}, speech)

        def held_out(f: BinaryIO) -> None:
            piece = HELD_OUT_SECONDS * SR
            jobs = [(str(work), name, k, min(64, total - k))
                    for name in ("speech_test", "noise_test")
                    for total in [len(np.load(work / f"{name}.npy", mmap_mode="r")) // piece]
                    for k in range(0, total, 64)]
            np.save(f, np.concatenate(pool.map(_stretches, jobs)))

        _made(work, "held_out_features.npy", {"seconds": HELD_OUT_SECONDS}, held_out)

        for name in ("pos_train", "adv_train", "pos_test", "adv_test", "own_train"):
            if not (work / f"{name}.npz").exists():
                continue
            test = name.endswith("test")
            # Each training clip is heard in several rooms; the few of a recording in many.
            rounds = 1 if test else cfg.own_rounds if name == "own_train" else cfg.rounds
            # Someone talking first: a clip of the other speech, of the same half as this.
            leads_from = None if name == "own_train" else "adv_test" if test else "adv_train"

            def windows(f: BinaryIO, name=name, test=test, rounds=rounds,
                        leads_from=leads_from) -> None:
                rng = np.random.default_rng(int(digest(name), 16))
                clips = load_clips(work / f"{name}.npz") * rounds
                leads = leads_from and load_clips(work / f"{leads_from}.npz")
                jobs = [(str(work), "noise_test" if test else "noise_train",
                         int(rng.integers(1 << 31)), clips[k:k + 256],
                         leads and [leads[i] for i in rng.integers(len(leads), size=256)])
                        for k in range(0, len(clips), 256)]
                np.save(f, np.concatenate(pool.map(_windows, jobs)))

            _made(work, f"{name}_features.npy",
                  {"clips": made.get(f"{name}.npz"), "rounds": rounds, "leads": leads_from,
                   "lead clips": leads_from and made.get(f"{leads_from}.npz")}, windows)


# ---------------------------------------------------------------- train

def export(layers: list, path: Path) -> None:
    """The network as ONNX, in the shape openWakeWord loads: (n, 16, 96) -> (n, 1)."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper
    nodes = [helper.make_node("Flatten", ["x"], ["h0"], axis=1)]
    weights, last = [], "h0"
    for i, (w, b, gamma, beta) in enumerate(layers):
        weights += [numpy_helper.from_array(w, f"w{i}"), numpy_helper.from_array(b, f"b{i}")]
        final = gamma is None
        nodes.append(helper.make_node("Gemm", [last, f"w{i}", f"b{i}"], [f"g{i}"], transB=1))
        if final:
            nodes.append(helper.make_node("Sigmoid", [f"g{i}"], ["y"]))
            break
        weights += [numpy_helper.from_array(gamma, f"s{i}"), numpy_helper.from_array(beta, f"o{i}")]
        nodes.append(helper.make_node("LayerNormalization", [f"g{i}", f"s{i}", f"o{i}"],
                                      [f"n{i}"], axis=-1, epsilon=1e-5))
        nodes.append(helper.make_node("Relu", [f"n{i}"], [f"h{i + 1}"]))
        last = f"h{i + 1}"
    graph = helper.make_graph(
        nodes, path.stem,
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, ["n", 16, 96])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, ["n", 1])], weights)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=8)
    onnx.checker.check_model(model)
    path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, path)


def wakes(scores: np.ndarray, threshold: float) -> int:
    """How many times a stream of scores, one per 80 ms, would have woken the bindle."""
    over = np.flatnonzero(scores >= threshold)
    count = at = 0
    while at < len(over):
        count += 1
        at = int(np.searchsorted(over, over[at] + REFRACTORY, side="right"))
    return count


def quiet_threshold(scores: np.ndarray, allowed: float) -> float:
    """The lowest threshold that wakes the bindle at most `allowed` times over a stream
    of scores, and above which every threshold does too."""
    best = float(scores.max()) + 1e-3
    for threshold in np.linspace(best, float(scores.min()), 2000):
        if wakes(scores, threshold) > allowed:
            break
        best = float(threshold)
    return best


def train(cfg: argparse.Namespace) -> None:
    import torch
    from torch import nn
    work = cfg.work
    torch.manual_seed(0)
    rng = np.random.default_rng(2)
    dev = "mps" if torch.backends.mps.is_available() else "cpu"

    print("loading features...", flush=True)
    acav = np.load(work / "acav.npy", mmap_mode="r")  # 17 GB, read as it is asked for
    pos, adv, speech = (np.load(work / f"{n}_train_features.npy")
                        for n in ("pos", "adv", "speech"))
    own = work / "own_train_features.npy"
    own = np.load(own) if own.exists() else pos  # a real voice, when there is one
    pos_test, adv_test = (torch.tensor(np.load(work / f"{n}_test_features.npy"),
                                       dtype=torch.float32, device=dev) for n in ("pos", "adv"))
    stream = np.load(work / "val.npy")  # 10.7 hours of talk and music, one embedding per 80 ms
    hours = len(stream) * 0.08 / 3600
    val = torch.tensor(np.lib.stride_tricks.sliding_window_view(stream, 16, axis=0)
                       .transpose(0, 2, 1).copy(), device=dev)

    body = []
    for i in range(cfg.blocks + 1):
        body += [nn.Linear(16 * 96 if i == 0 else cfg.width, cfg.width), nn.LayerNorm(cfg.width),
                 nn.ReLU(), nn.Dropout(cfg.dropout)]
    net = nn.Sequential(nn.Flatten(), *body, nn.Linear(cfg.width, 1)).to(dev)
    opt = torch.optim.AdamW(net.parameters(), lr=cfg.lr, weight_decay=1e-2)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=cfg.lr, total_steps=cfg.steps,
                                                pct_start=0.1)
    bce = nn.BCEWithLogitsLoss(reduction="none")
    # What is measured and kept is the average of the last thousand steps or so: with
    # so much resting on a few hard examples, any single step is a noisy place to stop.
    smooth = torch.optim.swa_utils.AveragedModel(
        net, multi_avg_fn=torch.optim.swa_utils.get_ema_multi_avg_fn(0.999))
    smooth.eval()

    def logits(x: torch.Tensor) -> np.ndarray:
        with torch.no_grad():
            return torch.cat([smooth(x[k:k + 65536]).flatten()
                              for k in range(0, len(x), 65536)]).cpu().numpy()

    for step in range(1, cfg.steps + 1):
        # Other talk comes three ways: 2000 hours of it as openWakeWord heard it, and
        # people reading and phrases that sound like ours as this script's rooms make
        # them sound, without which the model takes the rooms for the phrase.
        batch = np.concatenate([acav[np.sort(rng.integers(len(acav), size=2048))],
                                speech[rng.integers(len(speech), size=1024)],
                                adv[rng.integers(len(adv), size=512)],
                                pos[rng.integers(len(pos), size=384)],
                                own[rng.integers(len(own), size=128)]])
        x = torch.tensor(batch, dtype=torch.float32, device=dev)
        y = torch.zeros(len(x), 1, device=dev)
        y[-512:] = 1
        loss = bce(net(x), y).flatten()
        # A false wake costs far more than a missed one, and more so as training goes
        # on: first learn the phrase, then learn what is not it.
        weight = cfg.negative_weight ** min(step / (0.5 * cfg.steps), 1)
        loss = loss[-512:].mean() + weight * loss[:-512].mean()
        opt.zero_grad()
        loss.backward()
        opt.step()
        sched.step()
        smooth.update_parameters(net)
        if step % 5000 == 0 or step == cfg.steps:
            # Where it stands, at the threshold that keeps it quiet enough. Only to
            # watch: nothing is chosen by this, so the test's voices stay unseen.
            at = quiet_threshold(logits(val), cfg.max_false_per_hour * hours)
            print(f"step {step}: loss {loss.item():.4f}  at {cfg.max_false_per_hour} false "
                  f"wakes/hour: heard {(logits(pos_test) >= at).mean():.1%}, soundalikes "
                  f"taken {(logits(adv_test) >= at).mean():.1%}", flush=True)

    linear = [m for m in smooth.module if isinstance(m, nn.Linear)]
    norms = [m for m in smooth.module if isinstance(m, nn.LayerNorm)]
    layers = [(lin.weight.detach().cpu().numpy(), lin.bias.detach().cpu().numpy().copy(),
               *((n.weight.detach().cpu().numpy(), n.bias.detach().cpu().numpy())
                 if n else (None, None)))
              for lin, n in zip(linear, [*norms, None], strict=False)]
    # The threshold that keeps it quiet enough through those hours becomes a score of
    # 0.5. The test counts false wakes on other hours than these.
    layers[-1][1][:] -= quiet_threshold(logits(val), cfg.max_false_per_hour * hours)
    export(layers, cfg.out)
    print("saved", cfg.out, flush=True)


# ---------------------------------------------------------------- test

def _listen(job: tuple) -> list[float]:
    """The highest score the model gives each clip, hearing them as the bindle does:
    80 ms at a time, one after the other, the phrase ending 2.2 s into its 3 s."""
    work, model, seed, clips = job
    from openwakeword.model import Model
    rng = np.random.default_rng(seed)
    m = Model(wakeword_models=[model], inference_framework="onnx")
    best = []
    for clip in clips:
        audio = in_a_room(clip, rng, sound_of(work, "noise_test"), rooms_of(work), 38 * FRAME,
                          int(2.2 * SR))
        got = []
        for k in range(0, len(audio), FRAME):
            scores = m.predict(audio[k:k + FRAME])
            assert isinstance(scores, dict)  # a pair only with `timing=True`
            got.append(max(scores.values()))
        best.append(float(max(got[12:])))  # the first second may still be the last clip
    return best


def evaluate(cfg: argparse.Namespace) -> None:
    """How the model does on what had no part in making it: voices and takes of a
    recording kept out of training, and hours of talk neither it nor its threshold
    has met."""
    import onnxruntime as ort
    work = cfg.work
    session = ort.InferenceSession(str(cfg.out))
    held_out = np.load(work / "held_out_features.npy")  # (pieces, embeddings in each, 96)
    quiet = []
    for k in range(0, len(held_out), 64):
        windows = np.lib.stride_tricks.sliding_window_view(
            held_out[k:k + 64].astype(np.float32), 16, axis=1).transpose(0, 1, 3, 2)
        scores = np.asarray(
            session.run(None, {"x": np.ascontiguousarray(windows.reshape(-1, 16, 96))})[0])
        quiet += list(scores.reshape(len(windows), -1))
    hours = sum(map(len, quiet)) * 0.08 / 3600

    with Pool(cfg.procs) as pool:
        def heard(name: str, times: int = 1) -> np.ndarray:
            clips = load_clips(work / f"{name}.npz") * times
            jobs = [(str(work), str(cfg.out), k, clips[k:k + 64])
                    for k in range(0, len(clips), 64)]
            return np.array([s for part in pool.map(_listen, jobs) for s in part])

        pos, adv = heard("pos_test"), heard("adv_test")
        own = heard("own_test", times=20) if (work / "own_test.npz").exists() else None

    print(f"\n{cfg.out.name}: {len(pos)} clips of the phrase, {len(adv)} of other speech, "
          f"{hours:.1f} hours of talk and other sound")
    result = {}
    for t in (0.3, 0.5, 0.7, 0.9):
        result[str(t)] = r = {
            "heard": round(float((pos >= t).mean()), 4),
            "own_voice_heard": own if own is None else round(float((own >= t).mean()), 4),
            "false_wakes_per_hour": round(sum(wakes(q, t) for q in quiet) / hours, 3),
            "soundalikes_taken": round(float((adv >= t).mean()), 4)}
        mine = "" if own is None else f"the recorded voice {r['own_voice_heard']:.1%}, "
        print(f"  threshold {t}: heard {r['heard']:.1%}, {mine}false wakes "
              f"{r['false_wakes_per_hour']:.2f}/hour, soundalikes taken "
              f"{r['soundalikes_taken']:.1%}")
    (work / "test.json").write_text(json.dumps(result, indent=1))


STEPS = {"fetch": fetch, "synth": synth, "features": features, "train": train, "test": evaluate}


def main() -> None:
    models = Path(os.environ.get("HOBO_MODELS_DIR", "models"))  # where Hobo keeps its own
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    p.add_argument("step", choices=[*STEPS, "all"])
    p.add_argument("--phrase", default="hey hobo")
    p.add_argument("--soundalikes", type=Path,
                   help="a file of phrases that sound like yours, one a line; needed for "
                        "any phrase but \"hey hobo\"")
    p.add_argument("--work", type=Path, default=models / "wake-word-training",
                   help="downloads and clips; about 45 GB")
    p.add_argument("--out", type=Path, help="default: <phrase>.onnx beside Hobo's models")
    p.add_argument("--kokoro", type=Path, default=models,
                   help="where Hobo's own voice is, to train on it too")
    p.add_argument("--scale", type=float, default=1.0, help="more or fewer clips per voice")
    p.add_argument("--rounds", type=int, default=3, help="rooms each training clip is heard in")
    p.add_argument("--recordings", type=Path, nargs="*", default=[],
                   help="recordings of you saying the phrase many times, with pauses between")
    p.add_argument("--own-rounds", type=int, default=300, help="rooms each of those is heard in")
    p.add_argument("--speech-windows", type=int, default=400_000,
                   help="windows of read speech to train against")
    p.add_argument("--steps", type=int, default=60000)
    p.add_argument("--width", type=int, default=256)
    p.add_argument("--blocks", type=int, default=3)
    p.add_argument("--negative-weight", type=float, default=100000.0)
    p.add_argument("--lr", type=float, default=3e-4)
    p.add_argument("--dropout", type=float, default=0.0)
    p.add_argument("--max-false-per-hour", type=float, default=0.5)
    p.add_argument("--procs", type=int, default=12)
    cfg = p.parse_args()
    if cfg.steps < 1 or cfg.speech_windows < 256 or cfg.procs < 1:
        p.error("--steps and --procs must be at least 1, --speech-windows at least 256")
    if missing := [f for f in cfg.recordings if not f.is_file()]:
        p.error(f"no recording at {missing[0]}")
    if cfg.soundalikes:
        cfg.soundalikes = [line.strip() for line in cfg.soundalikes.read_text().splitlines()
                           if line.strip()]
    elif cfg.phrase != "hey hobo":
        p.error("the soundalikes this script knows are those of \"hey hobo\": list your "
                "phrase's in a file and give it as --soundalikes")
    else:
        cfg.soundalikes = SOUNDALIKES
    cfg.out = cfg.out or models / (cfg.phrase.replace(" ", "_") + ".onnx")
    cfg.work.mkdir(parents=True, exist_ok=True)
    for name, step in STEPS.items():
        if cfg.step in (name, "all"):
            step(cfg)


if __name__ == "__main__":
    main()
