# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "numpy", "scipy", "soundfile", "pyarrow", "pyyaml", "mmap_ninja",
#     "tensorflow>=2.18", "tensorboard", "ai-edge-litert", "pymicro-features",
#     "pymicro-wakeword",
#     # Imported by microWakeWord's modules, though nothing here uses them. The last is
#     # the fork its own notebook installs.
#     "audiomentations", "datasets", "webrtcvad-wheels",
#     "audio-metadata @ git+https://github.com/whatsnowplaying/audio-metadata@d4ebb238e6a401bb1a5aaaac60c9e2b3cb30929f",
# ]
# ///
# What this script needs is listed above and installed by `uv run` in a place of its
# own, not in the workspace's .venv, where an editor looks for it.
# pyright: reportMissingImports=false
"""Train a microWakeWord model for the wake phrase: the kind a microcontroller runs.

    uv run tools/train_wake_word.py fetch synth
    uv run tools/train_micro_wake_word.py all

It is train_wake_word.py's recipe with another model at the end, so that the two can
be told apart by the model alone. The first command makes what both train on: the
phrase and its soundalikes in many synthetic voices, the rooms, the noise and the
people reading aloud. This script hears the same clips in the same rooms over the same
noise, and `test` plays both models the very same sound.

Two things differ, because this model listens to sound itself where openWakeWord's
listens to what Google's speech model made of it. The 2000 hours of other talk that
script trains against exist only as that model's embeddings, so here microWakeWord's
own sets stand in for them: talk, dinner parties, music and noise as this model's
front end hears them. And the network and its training are microWakeWord's own
(`microwakeword.train`), for a file the board's firmware loads as it is.

The steps, each also a command of its own: `fetch` (about 6 GB more, 25 GB unpacked,
into `micro/` in the work directory), `features`, `train`, `test`. A step whose output
is there, made with the same settings, is not done again, except `train`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterable, Iterator
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import train_wake_word as first  # the clips, the rooms and the noise are its

SR, FRAME = first.SR, first.FRAME
HEARD = 3 * SR  # the sound made of each clip: a second more than the model sees, so the
#                 front end has got used to the room by then, as it has on the board
AFTER = int(0.3 * SR)  # the phrase ends up to this long before the sound does: the board
#                        wants the model sure of it several times in a row
STEP_MS = 10  # the front end gives 40 numbers every 10 ms
PER_FRAME = FRAME * 1000 // SR // STEP_MS  # of those in the 80 ms the bindle hears at a time
SCALE = 0.0390625  # the trainer's own, for features kept as whole numbers
SLIDING = 5  # the board averages this many of the model's answers; so does the bindle
VALIDATION = 20  # one clip in so many is kept to choose the weights by, not trained on
# The last hours of the people reading are kept for that too, and for the cutoff: heard
# as they are, hour after hour. Without them the model was chosen on dinner parties
# alone, and woke four times as often to someone reading as to a party.
ASIDE = 5 * 3600 * SR
PIECE = 10 * SR  # the reading that is trained on is kept in pieces this long
# The trainer is not on PyPI, and installed from git it lacks half its modules.
TRAINER = "https://github.com/kahrendt/microWakeWord"
TRAINER_AT = "4665173cd35f1cff9a61e06fc427f124766c488e"
THEIRS = "https://huggingface.co/datasets/kahrendt/microwakeword/resolve/main"
# What stands in for openWakeWord's 2000 hours, and how much of a batch each is: the
# same share that script gives its own.
NEGATIVE = {"speech": 819, "dinner_party": 819, "no_speech": 410}
READ = 512  # and of people reading on and on, which those 2000 hours have and these less
MINED = 512  # and of what an earlier model took for the phrase in all that
MISTAKEN = 0.5  # how sure it must have been of that, for it to count
AMBIENT = "dinner_party_eval"  # hours of talk the weights and the cutoff are chosen on
# The network of microWakeWord's training notebook, close to its "okay nabu".
NET = {"pointwise_filters": "64,64,64,64", "repeat_in_block": "1,1,1,1",
       "mixconv_kernel_sizes": "[5],[7,11],[9,15],[23]", "residual_connection": "0,0,0,0",
       "first_conv_filters": 32, "first_conv_kernel_size": 5, "stride": 3}
# How much of the board's memory the model is given. Not measured: no interpreter for
# microcontrollers runs here. ESPHome says at start-up if it is too little.
ARENA = 30000


# ---------------------------------------------------------------- what is made already

def _made_folder(micro: Path, name: str, how: dict, make: Callable[[Path], None]) -> None:
    """Has `make` fill the folder `name`, unless it is there and was made this way. One
    left half made is made again, whatever the settings."""
    path, stamps = micro / name, first.stamps(micro)
    if path.exists() and stamps.get(name) == how:
        return
    if stamps.pop(name, None) is not None:
        (micro / "made.json").write_text(json.dumps(stamps, indent=1))
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    make(path)
    first.stamp(micro, name, how)
    print("made", name, flush=True)


def _clips(work: Path, name: str) -> list[np.ndarray]:
    path = work / f"{name}.npz"
    if not path.exists():
        raise SystemExit(f"no {path}: this trains on train_wake_word.py's clips, so run "
                         f"`uv run tools/train_wake_word.py fetch synth` first")
    return first.load_clips(path)


# ---------------------------------------------------------------- fetch

def fetch(cfg: argparse.Namespace) -> None:
    micro = cfg.micro

    def trainer(path: Path) -> None:
        subprocess.run(["git", "clone", "-q", TRAINER, path], check=True)
        subprocess.run(["git", "-C", path, "checkout", "-q", TRAINER_AT], check=True)

    _made_folder(micro, "microWakeWord", {"at": TRAINER_AT}, trainer)
    for name in (*NEGATIVE, AMBIENT):
        def unpacked(path: Path, name=name) -> None:
            packed = micro / "negative" / f"{name}.zip"
            if not packed.exists():
                print("fetching", packed.name, flush=True)
                subprocess.run(["curl", "-sfL", "-o", f"{packed}.part",
                                f"{THEIRS}/{name}.zip"], check=True)
                Path(f"{packed}.part").rename(packed)
            with zipfile.ZipFile(packed) as z:
                z.extractall(path.parent)  # each holds one folder, of its own name
            packed.unlink()

        _made_folder(micro, f"negative/{name}", {}, unpacked)


# ---------------------------------------------------------------- features

def spectrogram(audio: np.ndarray) -> np.ndarray:
    """What the board's front end makes of 16-bit sound: 40 numbers for every 10 ms,
    kept as the whole numbers they are before the trainer scales them."""
    from pymicro_features import MicroFrontend
    front, data, rows, at = MicroFrontend(), audio.tobytes(), [], 0
    while at + 320 <= len(data):
        got = front.process_samples(data[at:at + 320])
        at += got.samples_read * 2
        if got.features:
            rows.append(got.features)
    return np.round(np.array(rows, np.float32) / SCALE).astype(np.uint16)


def _in_rooms(job: tuple) -> np.ndarray:
    """Each clip as a microphone in a room might hear it, ending as the sound does."""
    work, seed, clips, leads, own = job
    rng = np.random.default_rng(seed)
    if own:  # recordings of one person: said faster and slower, higher and lower
        from scipy.signal import resample
        clips = [np.asarray(resample(c, int(len(c) * rng.uniform(0.8, 1.25)))).astype(np.int16)
                 for c in clips]
    return np.stack([spectrogram(first.in_a_room(
        clip, rng, first.sound_of(work, "noise_train"), first.rooms_of(work), HEARD,
        HEARD - int(rng.integers(0, AFTER)),
        lead if lead is not None and rng.random() < 0.3 else None))
        for clip, lead in zip(clips, leads, strict=False)])  # leads may be fewer


def _read_aloud(job: tuple) -> np.ndarray:
    """People reading, cut anywhere, and a few stretches with nobody talking at all."""
    work, seed, count = job
    rng = np.random.default_rng(seed)
    speech = first.sound_of(work, "speech")
    clips = []
    for _ in range(count):
        at = int(rng.integers(len(speech) - ASIDE - HEARD))
        length = int(rng.uniform(0.5, 3) * SR)
        clips.append(np.asarray(speech[at:at + length]) if rng.random() < 0.9 else None)
    return _in_rooms((work, seed, clips, [None] * count, False))


def _as_it_is(job: tuple) -> list[np.ndarray]:
    """Stretches of the people reading, with no room and no noise put to them."""
    work, starts, length = job
    speech = first.sound_of(work, "speech")
    return [spectrogram(np.asarray(speech[at:at + length])) for at in starts]


def _keep(path: Path, name: str, heard: Iterable[np.ndarray], held: Callable[[int], bool]) -> None:
    """Writes what was heard where the trainer looks for it: most to train on, and those
    `held` says, by their number, to choose the weights by."""
    from mmap_ninja.ragged import RaggedMmap
    aside: list[np.ndarray] = []

    def rest() -> Iterator[np.ndarray]:
        at = 0
        for part in heard:
            for one in part:
                if held(at):
                    aside.append(one)
                else:
                    yield one
                at += 1

    for split, some in (("training", rest()), ("validation", aside)):  # in this order
        (path / split).mkdir()
        RaggedMmap.from_generator(out_dir=str(path / split / f"{name}_mmap"),
                                  sample_generator=some, batch_size=1024, verbose=False)


def features(cfg: argparse.Namespace) -> None:
    work, micro = cfg.work, cfg.micro
    first.pools(work)
    if cfg.recordings:
        first.recordings(cfg)
    made = first.stamps(work)
    with Pool(cfg.procs) as pool:
        for name in ("pos_train", "adv_train", "own_train"):
            if name == "own_train" and not (work / "own_train.npz").exists():
                continue
            own = name == "own_train"
            # Each clip is heard in several rooms; the few of a recording in many.
            rounds = cfg.own_rounds if own else cfg.rounds
            how = {"clips": made.get(f"{name}.npz"), "rounds": rounds, "heard": HEARD,
                   "after": AFTER, "lead clips": None if own else made.get("adv_train.npz")}

            def rooms(path: Path, name=name, own=own, rounds=rounds) -> None:
                rng = np.random.default_rng(int(first.digest(name, "micro"), 16))
                clips = _clips(work, name)
                # Someone talking first: a clip of the other speech.
                leads = None if own else _clips(work, "adv_train")
                order = [i for _ in range(rounds) for i in range(len(clips))]
                jobs = [(str(work), int(rng.integers(1 << 31)),
                         [clips[i] for i in order[k:k + 256]],
                         [leads[i] for i in rng.integers(len(leads), size=256)] if leads
                         else [None] * 256, own)
                        for k in range(0, len(order), 256)]
                # A clip kept aside is kept aside in every room it is heard in.
                _keep(path, name, pool.imap(_in_rooms, jobs),
                      lambda at: order[at] % VALIDATION == 0)

            _made_folder(micro, f"features/{name}", how, rooms)

        def reading(path: Path) -> None:
            rng = np.random.default_rng(1)
            jobs = [(str(work), int(rng.integers(1 << 31)), 256)
                    for _ in range(cfg.speech_windows // 256)]
            _keep(path, "speech", pool.imap(_read_aloud, jobs), lambda at: at % VALIDATION == 0)

        _made_folder(micro, "features/speech", {"windows": cfg.speech_windows, "heard": HEARD,
                                                "after": AFTER, "aside": ASIDE}, reading)

        def on_and_on(path: Path) -> None:
            from mmap_ninja.ragged import RaggedMmap
            rng = np.random.default_rng(2)
            trained = len(first.sound_of(str(work), "speech")) - ASIDE
            starts = rng.integers(trained - PIECE, size=int(cfg.read_hours * 3600 * SR / PIECE))
            # What is kept aside is heard in minutes: the trainer cuts those up itself.
            for split, at, length in (("training", starts, PIECE), ("validation_ambient",
                                      range(trained, trained + ASIDE, 60 * SR), 60 * SR)):
                jobs = [(str(work), list(at[k:k + 32]), length) for k in range(0, len(at), 32)]
                (path / split).mkdir()
                RaggedMmap.from_generator(
                    out_dir=str(path / split / "read_mmap"), batch_size=256, verbose=False,
                    sample_generator=(one for part in pool.imap(_as_it_is, jobs) for one in part))

        _made_folder(micro, "features/read", {"hours": cfg.read_hours, "aside": ASIDE}, on_and_on)


# ---------------------------------------------------------------- the model as it is run

def _bindles_wake_word():
    """The bindle's own wakeword.py, read from its file: this script runs in a place of
    its own, where the bindle's package is not installed. It needs numpy alone until a
    model is run, which this script's own `Ears` does."""
    path = Path(__file__).resolve().parents[1] / "packages/bindle/src/bindle/wakeword.py"
    spec = importlib.util.spec_from_file_location("bindle_wakeword", path)
    assert spec and spec.loader, path  # a file of Python: there is a loader for it
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The model's answer on the scale the bindle's threshold is on, where 0.5 is where the
# model was found quiet enough: the bindle's own, so that the scores here are what the
# bindle wakes at. It was a copy, to be kept alike by hand.
score = _bindles_wake_word().score


class Ears:
    """The model as the bindle runs it, and as the board does: the front end's numbers
    three at a time, and the average of its last few answers."""

    def __init__(self, manifest: Path) -> None:
        from pymicro_wakeword import MicroWakeWord, MicroWakeWordFeatures
        self.model = MicroWakeWord.from_config(manifest)
        self.front = MicroWakeWordFeatures()

    def see(self, spectrogram: np.ndarray) -> np.ndarray:
        """Its highest answer in each 80 ms of sound given as the front end's numbers."""
        answers = [self.model.process_streaming_prob(row.reshape(1, 1, -1)) or 0.0
                   for row in spectrogram.astype(np.float32) * SCALE]
        whole = len(answers) // PER_FRAME * PER_FRAME
        return np.array(answers[:whole], np.float32).reshape(-1, PER_FRAME).max(axis=1)

    def hear(self, frame: bytes) -> float:
        """Its score for 80 ms of sound."""
        best = 0.0
        for row in self.front.process_streaming(frame):
            best = max(best, self.model.process_streaming_prob(row) or 0.0)
        return score(best, self.model.probability_cutoff)


def _ears(manifest: str) -> Ears:
    if manifest not in first.loaded:
        first.loaded[manifest] = Ears(Path(manifest))
    return first.loaded[manifest]


def _manifest(cfg: argparse.Namespace, cutoff: float) -> Path:
    """The file that goes with the model, as ESPHome and the bindle read it."""
    path = cfg.out.with_suffix(".json")
    path.write_text(json.dumps({
        "type": "micro", "wake_word": cfg.phrase, "author": "tools/train_micro_wake_word.py",
        "model": cfg.out.name, "trained_languages": ["en"], "version": 2,
        "micro": {"probability_cutoff": round(cutoff, 4), "feature_step_size": STEP_MS,
                  "sliding_window_size": SLIDING, "tensor_arena_size": ARENA,
                  "minimum_esphome_version": "2024.7.0"}}, indent=2) + "\n")
    return path


# ---------------------------------------------------------------- train

def _seen(job: tuple) -> np.ndarray:
    manifest, folder, which = job
    from mmap_ninja.ragged import RaggedMmap
    return _ears(manifest).see(RaggedMmap(folder)[which])


def _mistaken(job: tuple) -> list[np.ndarray]:
    """What the model takes for the phrase in sound that has none: each such stretch
    up to where it was surest, and a little further, as the phrase is trained."""
    manifest, folder, some = job
    from mmap_ninja.ragged import RaggedMmap
    ears, sound, found = _ears(manifest), RaggedMmap(folder), []
    for which in some:
        one = sound[which]
        answers = ears.see(one)
        at = 0
        while at < len(answers):
            if answers[at] < MISTAKEN:
                at += 1
                continue
            run = at + int(np.argmax(answers[at:at + first.REFRACTORY]))
            for later in (0, 10, 20):
                end = min((run + 1) * PER_FRAME + later, len(one))
                found.append(np.array(one[max(end - HEARD * 100 // SR, 0):end]))
            at += first.REFRACTORY
    return found


def _mine(cfg: argparse.Namespace) -> None:
    """Has the model just trained hear all the sound it was trained against, and keeps
    what it still takes for the phrase, to be trained against that most of all."""
    from mmap_ninja.ragged import RaggedMmap
    micro, manifest = cfg.micro, cfg.out.with_suffix(".json")
    shutil.rmtree(micro / "mined", ignore_errors=True)
    jobs = [(str(manifest), str(folder), range(k, min(k + 256, count)))
            for kept in (*(micro / "negative" / name for name in NEGATIVE),
                         micro / "features" / "read")
            for folder in sorted((kept / "training").glob("*_mmap"))
            for count in [len(RaggedMmap(str(folder)))] for k in range(0, count, 256)]
    with Pool(cfg.procs) as pool:
        found = [one for part in pool.imap_unordered(_mistaken, jobs, chunksize=4)
                 for one in part]
    if not found:
        raise SystemExit("the model takes nothing it was trained against for the phrase")
    (micro / "mined" / "training").mkdir(parents=True)
    RaggedMmap.from_generator(out_dir=str(micro / "mined" / "training" / "mined_mmap"),
                              sample_generator=found, batch_size=1024, verbose=False)
    print(f"kept {len(found)} stretches it took for the phrase", flush=True)


def train(cfg: argparse.Namespace) -> None:
    """Trains it, and then again from the start for each `--mine`, with what the one
    before wrongly woke to among what it is trained against."""
    if not (cfg.micro / "microWakeWord").exists():
        raise SystemExit(f"no trainer in {cfg.micro}: run the `fetch` step first")
    for again in range(cfg.mine + 1):
        if again:
            _mine(cfg)
        _fit(cfg, bool(again))


def _fit(cfg: argparse.Namespace, mined: bool) -> None:
    import yaml
    micro = cfg.micro
    run = micro / "run"
    shutil.rmtree(run, ignore_errors=True)
    own = (micro / "features" / "own_train").exists()

    def heard(folder: Path, share: float, truth: bool, cut: str) -> dict:
        return {"features_dir": str(folder), "sampling_weight": float(share), "truth": truth,
                "penalty_weight": 1.0, "truncation_strategy": cut, "type": "mmap"}

    ours = micro / "features"
    third = cfg.steps // 3
    config = {
        "window_step_ms": STEP_MS, "train_dir": str(run), "batch_size": cfg.batch,
        # What ends as the sound does is cut to its end. Other talk comes as it does
        # for openWakeWord: theirs, and people reading and phrases that sound like
        # ours as this script's rooms make them sound. And the reading as it is.
        "features": [
            heard(ours / "pos_train", 384 if own else 512, True, "truncate_start"),
            *([heard(ours / "own_train", 128, True, "truncate_start")] if own else []),
            heard(ours / "adv_train", 512, False, "truncate_start"),
            heard(ours / "speech", 1024, False, "truncate_start"),
            heard(ours / "read", READ, False, "random"),
            *([heard(micro / "mined", MINED, False, "truncate_start")] if mined else []),
            *(heard(micro / "negative" / name, share, False, "random")
              for name, share in NEGATIVE.items()),
            heard(micro / "negative" / AMBIENT, 0, False, "split"),
        ],
        "training_steps": [third, third, cfg.steps - 2 * third],
        "learning_rates": [cfg.lr, cfg.lr / 2, cfg.lr / 4],
        # A false wake costs more than a missed one.
        "positive_class_weight": [1], "negative_class_weight": [cfg.negative_weight],
        # No masking of the spectrograms: the rooms and the noise vary them already.
        "time_mask_max_size": [0], "time_mask_count": [0],
        "freq_mask_max_size": [0], "freq_mask_count": [0],
        "eval_step_interval": 1000,
        "clip_duration_ms": 1500,  # with what the network drops, it sees two seconds
        # The weights kept are those that hear the most of the clips kept aside while
        # staying quiet through the hours of talk: the trainer's own measure of it.
        "minimization_metric": None, "target_minimization": 0.9,
        "maximization_metric": "average_viable_recall",
    }
    run.mkdir(parents=True)
    (run / "training_parameters.yaml").write_text(yaml.dump(config))

    sys.path.insert(0, str(micro / "microWakeWord"))
    import microwakeword.model_train_eval as trainer
    from absl import logging
    from microwakeword import data, mixednet, utils
    from microwakeword.layers import modes

    logging.set_verbosity(logging.INFO)  # or the trainer says nothing of how it goes
    parser = argparse.ArgumentParser()
    mixednet.model_parameters(parser)
    flags = parser.parse_args([f"--{k}={v}" for k, v in NET.items()])
    flags.training_config = str(run / "training_parameters.yaml")
    config = trainer.load_config(flags, mixednet)
    sets = data.FeatureHandler(config)
    trainer.train_model(config, mixednet.model(flags, config["training_input_shape"],
                                               config["batch_size"]), sets, True)

    # As the board runs it: fed three slices at a time, its memory of the rest inside
    # it, and in 8-bit numbers.
    model = mixednet.model(flags, shape=config["training_input_shape"], batch_size=1)
    model.load_weights(run / "best_weights.weights.h5")
    utils.convert_model_saved(model, config, folder="stream",
                              mode=modes.Modes.STREAM_INTERNAL_STATE_INFERENCE)
    utils.convert_saved_model_to_tflite(config, audio_processor=sets,
                                        path_to_model=str(run / "stream"),
                                        folder=str(run / "tflite"), fname="model.tflite",
                                        quantize=True)
    cfg.out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(run / "tflite" / "model.tflite", cfg.out)

    # The cutoff that keeps it quiet enough through those hours of talk, as the board
    # would count it. The test counts false wakes on other hours than these.
    from mmap_ninja.ragged import RaggedMmap
    manifest = _manifest(cfg, 0.5)
    jobs = [(str(manifest), str(folder), i)
            for kept in (micro / "negative" / AMBIENT, ours / "read")
            for folder in sorted((kept / "validation_ambient").glob("*_mmap"))
            for i in range(len(RaggedMmap(str(folder))))]
    with Pool(cfg.procs) as pool:
        answers = np.concatenate(pool.map(_seen, jobs))
    hours = len(answers) * 0.08 / 3600
    cutoff = first.quiet_threshold(answers, cfg.max_false_per_hour * hours)
    if cutoff >= 1:
        print(f"it is never quiet enough: more than {cfg.max_false_per_hour} false wakes "
              f"an hour even when it has to be sure", flush=True)
    _manifest(cfg, min(cutoff, 0.999))
    print(f"saved {cfg.out} and {manifest.name}: cutoff {min(cutoff, 0.999):.3f}, set on "
          f"{hours:.1f} hours of talk", flush=True)


# ---------------------------------------------------------------- test

def _listen(job: tuple) -> list[float]:
    """The highest score the model gives each clip, hearing them as the bindle does:
    80 ms at a time, one after the other, the phrase ending 2.2 s into its 3 s. The
    sound is the very same that train_wake_word.py's test plays its model."""
    work, manifest, seed, clips = job
    rng = np.random.default_rng(seed)
    ears = _ears(manifest)
    best = []
    for clip in clips:
        audio = first.in_a_room(clip, rng, first.sound_of(work, "noise_test"), first.rooms_of(work),
                                38 * FRAME, int(2.2 * SR))
        got = [ears.hear(audio[k:k + FRAME].tobytes()) for k in range(0, len(audio), FRAME)]
        best.append(float(max(got[12:])))  # the first second may still be the last clip
    return best


def _stretch(job: tuple) -> np.ndarray:
    """Its score for every 80 ms of a stretch of sound, heard as it is."""
    work, manifest, name, start, length = job
    ears, sound = _ears(manifest), first.sound_of(work, name)
    return np.array([ears.hear(np.asarray(sound[k:k + FRAME]).tobytes())
                     for k in range(start, start + length, FRAME)], np.float32)


def evaluate(cfg: argparse.Namespace) -> None:
    """How the model does on what had no part in making it: the voices, the takes of a
    recording and the hours of talk that train_wake_word.py's test keeps for that."""
    work, manifest = cfg.work, cfg.out.with_suffix(".json")
    if not manifest.exists():
        raise SystemExit(f"no {manifest}: run the `train` step first")
    first.pools(work)
    piece = first.HELD_OUT_SECONDS * SR
    with Pool(cfg.procs) as pool:
        def heard(name: str, times: int = 1) -> np.ndarray:
            clips = _clips(work, name) * times
            jobs = [(str(work), str(manifest), k, clips[k:k + 64])
                    for k in range(0, len(clips), 64)]
            return np.array([s for part in pool.map(_listen, jobs) for s in part])

        pos, adv = heard("pos_test"), heard("adv_test")
        own = heard("own_test", times=20) if (work / "own_test.npz").exists() else None
        # The same sound, in the same pieces of ten seconds, 64 of them to a stretch.
        quiet = pool.map(_stretch, [
            (str(work), str(manifest), name, k * piece, min(64, total - k) * piece)
            for name in ("speech_test", "noise_test")
            for total in [len(np.load(work / f"{name}.npy", mmap_mode="r")) // piece]
            for k in range(0, total, 64)])
    hours = sum(map(len, quiet)) * 0.08 / 3600

    print(f"\n{cfg.out.name}: {len(pos)} clips of the phrase, {len(adv)} of other speech, "
          f"{hours:.1f} hours of talk and other sound")
    result = {}
    for t in (0.3, 0.5, 0.7, 0.9):
        result[str(t)] = {
            "heard": round(float((pos >= t).mean()), 4),
            "own_voice_heard": own if own is None else round(float((own >= t).mean()), 4),
            "false_wakes_per_hour": round(sum(first.wakes(q, t) for q in quiet) / hours, 3),
            "soundalikes_taken": round(float((adv >= t).mean()), 4)}
    (work / "test-micro.json").write_text(json.dumps(result, indent=1))

    # Beside the other model, if that script's test has been run on it.
    other = work / "test.json"
    both = {cfg.out.name: result,
            **({"openWakeWord's": json.loads(other.read_text())} if other.exists() else {})}
    for t in result:
        print(f"  threshold {t}:")
        for name, r in both.items():
            mine = "" if r[t]["own_voice_heard"] is None else (
                f"the recorded voice {r[t]['own_voice_heard']:.1%}, ")
            print(f"    {name:>16}: heard {r[t]['heard']:.1%}, {mine}false wakes "
                  f"{r[t]['false_wakes_per_hour']:.2f}/hour, soundalikes taken "
                  f"{r[t]['soundalikes_taken']:.1%}")
    if not other.exists():
        print("  for the other model: uv run tools/train_wake_word.py test --out <its .onnx>")


STEPS = {"fetch": fetch, "features": features, "train": train, "test": evaluate}


def main() -> None:
    models = Path(os.environ.get("HOBO_MODELS_DIR", "models"))  # where Hobo keeps its own
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    p.add_argument("step", choices=[*STEPS, "all"])
    p.add_argument("--phrase", default="hey hobo")
    p.add_argument("--work", type=Path, default=models / "wake-word-training",
                   help="where train_wake_word.py keeps its downloads and clips")
    p.add_argument("--micro", type=Path,
                   help="its downloads and what it makes of the clips; about 35 GB. "
                        "Default: micro/ in the work directory")
    p.add_argument("--out", type=Path, help="default: <phrase>.tflite beside Hobo's models; "
                                            "a .json of the same name goes with it")
    p.add_argument("--rounds", type=int, default=3, help="rooms each training clip is heard in")
    p.add_argument("--recordings", type=Path, nargs="*", default=[],
                   help="recordings of you saying the phrase many times, with pauses "
                        "between; those train_wake_word.py was given are used without")
    p.add_argument("--own-rounds", type=int, default=300, help="rooms each of those is heard in")
    p.add_argument("--speech-windows", type=int, default=150_000,
                   help="stretches of read speech to train against")
    p.add_argument("--read-hours", type=float, default=40,
                   help="of read speech as it is, with no room put to it, to train against")
    p.add_argument("--steps", type=int, default=60000)
    p.add_argument("--mine", type=int, default=0,
                   help="times it is trained again, against what it wrongly woke to; when "
                        "tried it made the model no quieter")
    p.add_argument("--batch", type=int, default=128)
    p.add_argument("--negative-weight", type=float, default=20.0)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--max-false-per-hour", type=float, default=0.5)
    p.add_argument("--procs", type=int, default=12)
    cfg = p.parse_args()
    if cfg.steps < 3 or cfg.speech_windows < 256 or cfg.procs < 1 or cfg.read_hours <= 0:
        p.error("--steps must be at least 3, --procs 1, --speech-windows 256 and "
                "--read-hours more than none")
    if missing := [f for f in cfg.recordings if not f.is_file()]:
        p.error(f"no recording at {missing[0]}")
    cfg.micro = cfg.micro or cfg.work / "micro"
    cfg.out = cfg.out or models / (cfg.phrase.replace(" ", "_") + ".tflite")
    cfg.micro.mkdir(parents=True, exist_ok=True)
    for name, step in STEPS.items():
        if cfg.step in (name, "all"):
            step(cfg)


if __name__ == "__main__":
    main()
