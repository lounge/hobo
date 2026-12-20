# The bindle on an ESP32-S3 board

Firmware for the Waveshare ESP32-S3-Audio-Board, in C on ESP-IDF 5.5. Like the Python
bindle, it is a client of Hobo over the protocol in `packages/protocol`.

It reads the settings `hobo-board-setup` wrote and joins the Wi-Fi. It then connects to
Hobo over `wss://`, checking Hobo's certificate against the `hobo-ca.pem` in those
settings, and says hello. From there it takes turns as the Python bindle does
(`packages/bindle/src/bindle/client.py`, which `main/bindle.c` follows step for step): it
hears the wake word, sends the command, plays the reply, and listens on for the answer
when Hobo asks something. It goes on listening while Hobo works and the reply plays: the
wake word there starts another command, and Hobo hears a "stop" in whatever else is said.
It holds a reply while someone talks over it, as Hobo tells it, and plays what Hobo says
unasked, such as a timer. A wrong token, or a certificate the settings do not vouch for,
stops it with a word on what to do.

Its ring of seven lights shows what it is doing, in the dashboard's colours:

| What it does | The lights |
|---|---|
| waits for the wake word | off |
| listens to a command | cyan |
| waits while Hobo works on it | one cyan light going round |
| speaks a reply, or a timer | white, breathing |
| holds a reply while someone talks over it | white, dim |
| listens for the answer to what it asked | violet |
| says what was not done, or the turn went wrong | amber, and for 3 s after |
| cannot reach the Wi-Fi or Hobo, and tries again | amber, slowly pulsing |
| must be set up again (a wrong token, a certificate it does not trust, no settings) | red |

Whether a reply asked something, and whether something was not done, Hobo says with the
reply (`asked` and `failed` in `speak_end`). A turn in which nothing was taken for a
command, as after a false wake, is no trouble: the lights only go out. The dashboard shows
the same ring beside each bindle, worked out by Hobo, and a board that is away as offline,
or red when Hobo turned it away for a wrong token.

It wakes to "Hey hobo" with the Mac bindle's own microWakeWord model,
`packages/bindle/src/bindle/hey_hobo.tflite`, built into the firmware with the manifest
beside it and run as the Mac runs it (`main/wake_word.cc`): a model trained again goes
onto a board with the firmware.

What it hears and plays are stand-ins so far (`main/stand_in.c`): the board's microphone
and speaker are not read yet (see `roadmap.md`). On a board it says a recorded "Hey Hobo,
what time is it?" (`main/wake.pcm` and `main/command.pcm`) once Hobo is ready; under QEMU,
whatever is typed on its console.

## ESP-IDF

Version 5.5.7, about 2 GB. The board needs 5.5.1 or later, and Mbed TLS 3.6, which
comes with it, was checked against Hobo's certificates (see `roadmap.md`).

```sh
mkdir -p ~/esp && cd ~/esp
git clone -b v5.5.7 --recursive --depth 1 --shallow-submodules \
    https://github.com/espressif/esp-idf.git esp-idf-v5.5.7
cd esp-idf-v5.5.7 && ./install.sh esp32s3
```

Then, in each shell that builds:

```sh
. ~/esp/esp-idf-v5.5.7/export.sh
```

## Build, and put it on a board

```sh
cd firmware
idf.py build merge-bin      # build/merged-binary.bin: all of it, from address 0
```

After a change to `sdkconfig.defaults`, delete `sdkconfig` first: ESP-IDF keeps what a
generated `sdkconfig` says over a default changed since. A build that needs a setting
turned on since stops and says so.

Then, with Hobo listening beyond its machine (`host = "0.0.0.0"` and a token, as
[Hobo on the network](../README.md#hobo-on-the-network) says) and the board on USB, from
the repo root:

```sh
uv run hobo-board-setup kitchen --room Kitchen --wifi "Home network" --firmware
```

It asks for the Wi-Fi password (`--open` for a network without one). It erases the board
and writes the firmware, the password, the bindle's name and room, Hobo's address
(`wss://<this machine>.local:8765`, or `--hobo-url`) and `hobo-ca.pem`, a token of the
board's own (kept under `[bindles]` in Hobo's `secrets.toml`, and the same each time it is
set up again), the chime it listens with (the Mac bindle's two notes, a 16-bit WAV of your
own, `--chime bell.wav`, five seconds at most, or `--chime none`), and how bright its
lights are, from `--lights 0` (off) to `100` (30 unless given). Timers, alarms and
reminders sound as Hobo sends them, as on any bindle.

Run it again to change any of them, or after a new `hobo-ca.pem`: without `--firmware`
it writes the settings and chime alone, onto the firmware already there. A board set up
before `--lights` was there lights at 30 until then. A board carried to another room needs
none of this: put it there by its name under `[rooms]` in Hobo's `config.toml`, and start
it up in its new room (see [The bindle's room](../README.md#the-bindles-room)).
`--firmware other.bin` takes another build. `--port` names the board's port should
esptool not find it; if it cannot reach the board, hold BOOT while plugging it in.
`idf.py monitor` shows the board's log.

The board keeps its settings unencrypted: whoever has it and a cable can read the Wi-Fi
password and its token. The token lets that board in and nothing else, not the dashboard
nor a bindle of another name. For a board lost or given away, delete its line under
`[bindles]`, or set up the one that replaces it with `--new-token`.

## Without the board: QEMU

ESP-IDF's QEMU emulates the ESP32-S3, with Ethernet in place of Wi-Fi. Install it once
(with Homebrew, on a Mac):

```sh
brew install libgcrypt glib pixman sdl2 libslirp
python ~/esp/esp-idf-v5.5.7/tools/idf_tools.py install qemu-xtensa
```

Then, with Hobo listening beyond its machine (`host = "0.0.0.0"` and a token, under
`[server]` in `config.toml` or `secrets.toml`, and Hobo started again), from the repo root:

```sh
uv run firmware/qemu.py qemu-bindle
```

This builds the firmware for QEMU in `build-qemu/`. It sets up an emulated board with
`hobo-board-setup --firmware`, from Hobo's `config/` (or `HOBO_CONFIG_DIR`), and runs it.
The board reaches Hobo by this machine's address on the network, which Hobo's certificate
covers: to the board, `127.0.0.1` is the board itself, and QEMU's network has no mDNS for
`.local` names. `--hobo-url` names a Hobo elsewhere. Ctrl-A, then X, ends it.

Its console is the board's microphone. Type `wake` and Enter for "Hey Hobo" and the
recorded command, which its wake word is to hear, or `say` for the command alone: an
answer to Hobo's question, or words over a reply, which Hobo hears as "What time is it?".
The log says what the bindle does (`listening`, `waiting`, `speaking`, `idle`, what Hobo
heard), how sure the wake word was and how long it takes a frame, how long the speaker
played and the most of it that waited in its queue, and each time it falls idle, the
memory free and how much of each task's stack was never used.

The QEMU build differs from the board's only in `sdkconfig.qemu`. It swaps Wi-Fi for
QEMU's Ethernet and leaves USB out: QEMU emulates no USB, and its USB-serial port would
hang at startup. Its PSRAM is quad where the board's is octal, which QEMU never finishes
starting. It says no recorded command by itself, as its console can be typed on. And it
has no lights: QEMU's RMT never finishes sending them a frame, so they only say in the
log what they would show (`lights: listening`). `qemu.py` makes its
`build-qemu/sdkconfig` afresh when the defaults change.

## The test

`tests/test_firmware.py` runs the firmware under QEMU against Hobo's own server, with
stand-ins for the speech models and the LLM. Boards run side by side, each typed on as its
microphone, against a Hobo of its own:
- one is not woken by the command alone, but by "Hey Hobo" on the frame the Mac's bindle
  wakes on or the next, and takes a turn, whose command must reach Hobo byte for byte;
  then it plays a timer Hobo says unasked, and one that says what was not done, which its
  lights show for 3 s after;
- one answers Hobo's question without the wake word, its lights violet as it listens;
- one is stopped over a reply, and cut off by the wake word over the next;
- one holds a reply while someone talks over it, and then plays it to its end;
- one with a wrong token must stop, its lights red;
- one that trusts another authority must refuse to connect, its lights red;
- one that starts before Hobo must try again, and blame no certificate: amber;
- one is given a reply longer than Hobo sends ahead (made 1 s for it), and must hold no
  more than that;
- one loses its Hobo half-way through a reply three times, and must come back to the next
  each time, keep no memory from one time to the next, and leave half a kilobyte of every
  stack unused.

And the wake word's features of sound, `main/features.c` built for this machine
(`tests/features_on_host.c`), must be the Mac bindle's value for value.

`uv run pytest` runs it with the rest where ESP-IDF and its QEMU are installed, and skips
it elsewhere. It builds the firmware first: a second or two once built, minutes the first
time.

A change to the protocol, or to what Hobo asks of a bindle, that the firmware does not
follow fails here, not on a board. The Python bindle and the firmware are two clients of
one protocol, so what the firmware already does is kept in step with the Python bindle.

## What is where

- `partitions.csv`: ESP-IDF's `nvs` (Wi-Fi's own state), `bindle` (the settings) and
  `chime`, whose layouts are in `packages/hobo/src/hobo/board.py`. Then two app slots of
  3 MB each, for updates over Wi-Fi later.
- `sdkconfig.defaults`: what differs from ESP-IDF's defaults. `idf.py menuconfig`
  changes the generated `sdkconfig`, which is not in git: carry what is to stay into
  `sdkconfig.defaults`.
- `main/settings.c`: reads the settings, as `board.py` writes them.
- `main/network.c`: Wi-Fi, or Ethernet under QEMU.
- `main/link.c`: the WebSocket to Hobo. What Hobo sends is handed on in order, through a
  buffer in PSRAM, to the bindle's task.
- `main/bindle.c`: the turns, in that one task: what `client.py` does, with what Hobo
  sends and what the microphone hears.
- `main/audio.c`: the microphone's frames, and the speaker's queue, where a reply waits in
  PSRAM to be played. Each in a task of its own.
- `main/lights.c`: the ring of lights (WS2812, GPIO 38, `BINDLE_LIGHTS_GPIO` under
  "Hobo's bindle" in `idf.py menuconfig`), drawn in a task of its own with Espressif's
  `led_strip`. What they show is decided in `bindle.c` (`light_up`).
- `main/wake_word.cc`: the wake word, on TensorFlow Lite Micro, in C++ as it is, behind
  `main/wake_word.h`. `main/features.c`: what it hears in sound, microWakeWord's
  features, as the Mac makes them.
- `main/sound.h`: the microphone and the speaker, as the rest uses them, and
  `main/stand_in.c`, which stands in for both until the board's are read.
- `qemu.py`: builds the firmware for QEMU and runs it, for you or for the test.
- `main/wake.pcm` and `main/command.pcm`: "Hey Hobo", with a quarter of a second of quiet
  after it as one waits for the chime, and the recorded command, in Hobo's voice at
  16 kHz. They are 16-bit mono with no header: what the stand-in microphone says, once per
  start on a board (`BINDLE_RECORDED_COMMAND`, under "Hobo's bindle" in `idf.py
  menuconfig`) and when typed for under QEMU. To record them again, from the repo root:

  ```sh
  uv run --with scipy python -c '
  import numpy as np, scipy.signal as s
  from hobo.config import load_config; from hobo.tts import KokoroTTS
  tts = KokoroTTS(load_config().tts)
  for name, text, quiet in (("wake", "Hey Hobo.", 4000), ("command", "What time is it?", 0)):
      pcm = s.resample_poly(np.frombuffer(tts.synthesize(text), np.int16), 2, 3)
      pcm = np.concatenate([pcm.round(), np.zeros(quiet)]).astype(np.int16)
      open(f"firmware/main/{name}.pcm", "wb").write(pcm.tobytes())'
  ```

- `dependencies.lock`: the versions of the components from Espressif's registry
  (`main/idf_component.yml`), which ESP-IDF fetches into `managed_components/`: the
  WebSocket client, TensorFlow Lite Micro with ESP-NN, ESPHome's
  esp-micro-speech-features, microWakeWord's front end, and `led_strip` for the lights.
