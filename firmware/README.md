# The bindle on an ESP32-S3 board

Firmware for the Waveshare ESP32-S3-Audio-Board, in C on ESP-IDF 5.5: a second client of
Hobo over the protocol in `packages/protocol`, taking turns as the Python bindle does
(`main/bindle.c` follows `packages/bindle/src/bindle/client.py` step for step).

It reads the settings `hobo-board-setup` wrote, joins the Wi-Fi, and connects over
`wss://`, checking Hobo's certificate against the `hobo-ca.pem` in those settings. It wakes
to "Hey hobo" with the Mac bindle's `hey_hobo.tflite`, built in with its manifest
(`main/wake_word.cc`): a retrained model goes onto a board with the firmware. It hears
"stop" and the wake word over a reply, answers Hobo's questions without the wake word,
holds a reply while someone talks over it, and plays what Hobo says unasked, such as a
timer. A wrong token stops it with a word on what to do. A certificate its settings do not
vouch for has it say what to do too, its lights red, and try again every 5 s, until Hobo
has one they vouch for or the board is set up again.

It hears with the board's first microphone and plays on its speaker (`main/sound.c`), with
ESP-SR's echo cancelling taking the speaker's sound out of what the microphone hears, from
the loopback the board wires into its ES7210 for it. Written from Waveshare's schematic and
demo code, and not yet run on a board: see [Bindles](../roadmap.md#bindles) in the roadmap,
and the log, which says after each reply how much echo it took out and how loud the
microphone and the loopback came.

`main/stand_in.c` stands in for both under QEMU, and on a board when chosen under "Hobo's
bindle" in `idf.py menuconfig` ("The microphone and speaker"), to try the rest without the
board's sound. On a board it says a recorded "Hey Hobo, what time is it?" once Hobo is
ready; under QEMU, whatever is typed on its console.

## Its ring of lights

Seven lights, in the dashboard's colours (the dashboard shows the same ring for each
bindle):

| Doing | Lights |
|---|---|
| waits for the wake word | off |
| listens to a command | cyan |
| waits while Hobo works on it | one cyan light going round |
| speaks a reply, or a timer | white, breathing |
| holds a reply while someone talks over it, or before it has begun | white, dim |
| listens for the answer to its question | violet |
| says what was not done, or the turn went wrong | amber, and for 3 s after |
| cannot reach the Wi-Fi or Hobo, and tries again | amber, slowly pulsing |
| must be set up again (a wrong token, a certificate it does not trust, no settings, an address of Hobo's it cannot use) | red |

Hobo says whether a reply asked something or says what was not done (`asked` and `failed`
in `speak_end`). A turn with no command, as after a false wake, only puts the lights out.

## ESP-IDF

Version 5.5.7, about 2 GB. The board needs 5.5.1 or later; its Mbed TLS 3.6 was checked
against Hobo's certificates.

```sh
mkdir -p ~/esp && cd ~/esp
git clone -b v5.5.7 --recursive --depth 1 --shallow-submodules \
    https://github.com/espressif/esp-idf.git esp-idf-v5.5.7
cd esp-idf-v5.5.7 && ./install.sh esp32s3
```

Then, in each shell that builds: `. ~/esp/esp-idf-v5.5.7/export.sh`

## Build, and put it on a board

```sh
cd firmware
idf.py build merge-bin      # build/merged-binary.bin: all of it, from address 0
```

After changing `sdkconfig.defaults`, delete `sdkconfig`: ESP-IDF keeps a generated
`sdkconfig` over a changed default. A build missing a setting it needs stops and says so.

With Hobo listening beyond its machine (`host = "0.0.0.0"` and a token: see
[Hobo on the network](../README.md#hobo-on-the-network)) and the board on USB, from the
repo root:

```sh
uv run hobo-board-setup kitchen --room Kitchen --wifi "Home network" --firmware
```

It asks for the Wi-Fi password (`--open` for none), erases the board, and writes the
firmware and:

- its name and room, and Hobo's address (`wss://<this machine>.local:8765`, or `--hobo-url`
  with another of this machine's names or addresses, which Hobo's certificate is for)
- `hobo-ca.pem`, and a token of its own, kept under `[bindles]` in Hobo's `secrets.toml`
  and the same each time it is set up again (`--new-token` for a new one)
- the chime it listens with: the Mac bindle's two notes, a 16-bit WAV of your own
  (`--chime bell.wav`, five seconds at most), or `--chime none`. Timers and alarms sound as
  Hobo sends them
- its lights' brightness, `--lights 0` (off) to `100`: 30 unless given, and for boards set
  up before there was `--lights`
- its sound as it is tuned, from what its log says after each reply: the microphones' gain
  (`--mic-gain`, 0 to 37 dB in steps of 3, 30 unless given), the gain of the speaker's sound
  fed back for echo cancelling (`--loopback-gain`, the same), and the speaker's volume
  (`--volume`, 0 to 100, 60); and the order its lights take their colours in, should cyan
  show as magenta (`--lights-order RGB`, GRB unless given). Each is tried by setting the
  board up again, without `--firmware`

Run it without `--firmware` to write the settings and chime alone, as after a new
`hobo-ca.pem`. A board moved to another room needs none of this: see `[rooms]` under
[The bindle's room](../README.md#the-bindles-room). `--firmware other.bin` takes another
build; `--port` names the port should esptool not find it; if it cannot reach the board,
hold BOOT while plugging it in. `idf.py monitor` shows the board's log.

The board keeps its settings unencrypted: with it and a cable, anyone can read the Wi-Fi
password and its token. The token lets in that board alone; to shut out one lost or given
away, see [Hobo on the network](../README.md#hobo-on-the-network).

## Updates over Wi-Fi

After its first flash, a board takes new firmware from Hobo. Build it (`idf.py build`), and
Hobo offers `build/hobo-bindle.bin` to each board built for the same machine
(`BINDLE_MACHINE` in menuconfig) that runs another, as it connects: restart Hobo, or the
board, to have it now. Every build there is offered: build one to keep from the boards
elsewhere (`idf.py -B build-try build`).

The board fetches it between turns over HTTPS from Hobo's own port, its lights waiting, and
starts it. Hobo's log says it was offered and fetched, and then that the board runs it. The
new firmware is on trial until Hobo lets it in: one that stops for good (a wrong token),
restarts first or has not reached Hobo in 5 minutes is given up, and the board starts the
one before. Hobo offers a board each build once while it runs, and logs one it did not
take; the board's log says why. A board does not fetch again a firmware it has given up.

## Without the board: QEMU

ESP-IDF's QEMU emulates the ESP32-S3, with Ethernet in place of Wi-Fi. Install it once
(with Homebrew, on a Mac):

```sh
brew install libgcrypt glib pixman sdl2 libslirp
python ~/esp/esp-idf-v5.5.7/tools/idf_tools.py install qemu-xtensa
```

Then, with Hobo listening beyond its machine as above (and started again), from the repo
root:

```sh
uv run firmware/qemu.py qemu-bindle
```

It builds for QEMU in `build-qemu/`, sets up an emulated board with `hobo-board-setup
--firmware` from Hobo's `config/` (or `HOBO_CONFIG_DIR`), and runs it. The board reaches
Hobo by this machine's network address, which Hobo's certificate covers: to the board,
`127.0.0.1` is itself, and QEMU's network has no mDNS. `--hobo-url` names a Hobo
elsewhere. Ctrl-A, then X, ends it.

Its console is the board's microphone: `wake` and Enter for "Hey Hobo" and the recorded
command, `say` for the command alone (an answer, or words over a reply), which Hobo hears
as "What time is it?". The log shows what the bindle does and what Hobo heard, the wake
word's score and time per frame, how long the speaker played and the most that waited in
its queue, and at each idle the free memory and each task's unused stack.

`sdkconfig.qemu` is all that differs from the board's build, and `qemu.py` remakes
`build-qemu/sdkconfig` when the defaults change:

- Ethernet for Wi-Fi
- no USB: QEMU emulates none, and its USB-serial port hangs at startup
- quad PSRAM for the board's octal, which QEMU never finishes starting
- the stand-ins for the microphone and speaker, with no recorded command of their own, as
  its console can be typed on
- lights only logged (`lights: listening`), as QEMU's RMT never finishes a frame

## Tests

`tests/test_firmware.py` runs boards side by side under QEMU, each against a Hobo of its
own with stand-ins for the speech models and the LLM, each with its lights:

- the wake word (and not the command alone), turns, answers, "stop" and the wake word over
  a reply, holding, speaking unasked
- a wrong token, another authority, a board started before Hobo
- a reply longer than Hobo sends ahead
- Hobo going away mid-reply: no memory kept, stacks with room to spare
- its way up stalling mid-reply: it keeps taking what Hobo sends, drops only its own audio,
  and comes back

One more board takes the protocol's shared cases (`packages/protocol/src/protocol/cases.py`)
from a scripted Hobo, as the Python bindle does in `test_bindle_cases.py`: its states,
lights and messages, step for step, among them the `played` reports of how far its speaker
has come. Then it takes what no Hobo sends today, as the Python bindle takes it: a message
and audio in fragments, keys in another case, and messages nested deeper than cJSON reads
(`CMakeLists.txt`), with no stack overflowing.

The test also checks `main/features.c`, built for this machine (`tests/features_on_host.c`),
against the Mac bindle's features value for value.

`uv run pytest` runs it where ESP-IDF and its QEMU are installed, and skips it elsewhere.
It builds the firmware first: minutes the first time, a second or two after. A change to
the protocol, or to what Hobo asks of a bindle, that the firmware does not follow fails
here, not on a board. `uv run pytest -m "not qemu"` leaves it out. CI on GitHub runs it in Espressif's image (`espressif/idf:v5.5.7`).

Four more need no QEMU, and take a second or two:

- `tests/test_firmware_on_host.py` builds `main/bindle.c` alone for this machine, with
  stand-ins for the rest (`tests/bindle_on_host.c`, and ESP-IDF's headers in
  `tests/on_host/`), and puts it through the shared cases, with time passing only as the
  test says; and through how strictly it reads a message. With a C compiler and ESP-IDF's
  cJSON, else skipped. A change to the turns fails there first.
- `tests/test_firmware_constants.py` holds what the C and the Python side each write down
  for themselves to the same: the bindle's waits, the rates, the chime's layout, the pings.
- `tests/test_firmware_resample.py` builds `main/resample.c` for this machine and measures
  it: Hobo's 24 kHz made into the board's 16 kHz keeps its level to 6 kHz, and what 16 kHz
  cannot hold does not come back below it.

- `tests/test_firmware_sound.py` builds `main/sound.c` for this machine, with stand-ins for
  its chips and drivers (`tests/sound_on_host.c`), and the address sanitizer: a read that
  fails part-way through a frame, a codec that does not answer or does not open, and which
  input each gain goes to.

## What is where

- `partitions.csv`: `nvs` (Wi-Fi's own state), `bindle` (the settings) and `chime`, laid
  out in `packages/hobo/src/hobo/board.py`; then two 3 MB app slots, for updates over
  Wi-Fi.
- `sdkconfig.defaults`: what differs from ESP-IDF's defaults. `idf.py menuconfig` changes
  the generated `sdkconfig` (not in git): carry what is to stay into `sdkconfig.defaults`.
- `main/settings.c`: reads the settings `board.py` writes.
- `main/network.c`: Wi-Fi, or Ethernet under QEMU.
- `main/link.c`: the WebSocket to Hobo. What Hobo sends goes on in order, through a PSRAM
  buffer, to the bindle's task. What the bindle says goes out in order from a task of the
  link's own (`sender`), through another, so that the bindle never waits on the network.
  While the network holds a send up, half a second of the microphone's audio waits and the
  rest is dropped, never a message. A send held up for 2 s fails, and the link is made
  again. Nothing said on a link that was lost goes out on the next.
- `main/bindle.c`: the turns, in that one task, from what Hobo sends and the microphone hears;
  and how far the speaker has come, told to Hobo (`played`, `report_played`).
- `main/update.c`: updates over Wi-Fi: what the hello says the board runs, the fetch into the
  other app slot, and the trial, which the bootloader's rollback ends
  (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`, brought by the first flash). Hobo's side is
  `packages/hobo/src/hobo/firmware.py`.
- `main/audio.c`: the microphone's frames and the speaker's queue in PSRAM, each in a task
  of its own; how much of the queue is still to play (`audio_left_us`).
- `main/lights.c`: the ring (WS2812 on GPIO 38, `BINDLE_LIGHTS_GPIO` under "Hobo's bindle"
  in `idf.py menuconfig`), drawn in a task of its own with `led_strip`; `bindle.c` decides
  what it shows (`light_up`).
- `main/wake_word.cc`, behind `main/wake_word.h`: the wake word on TensorFlow Lite Micro.
  `main/features.c`: its features of sound, as the Mac makes them.
- `main/sound.h`: the microphone and speaker as the rest uses them. `main/sound.c`: the
  board's, its ES7210 and ES8311 over one I2S port at 16 kHz, the amplifier switched by its
  I/O expander, and ESP-SR's echo cancelling. `main/resample.c`: what the speaker is given
  made into 16 kHz. `main/stand_in.c` stands in for both.
- `qemu.py`: builds and runs the firmware under QEMU, for you or the test.
- `main/wake.pcm`, `main/command.pcm`: "Hey Hobo" (with 0.25 s of quiet after, as one waits
  for the chime) and the command, in Hobo's voice, 16 kHz 16-bit mono, no header. Said once
  per start on a board with the stand-ins (`BINDLE_RECORDED_COMMAND`, under "Hobo's
  bindle" in menuconfig), and when typed under QEMU. To record them again, from the repo root:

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
  (`main/idf_component.yml`, fetched into `managed_components/`): the WebSocket client,
  TensorFlow Lite Micro with ESP-NN, ESPHome's esp-micro-speech-features (microWakeWord's
  front end), `led_strip`, `esp_codec_dev` for the codecs, and ESP-SR for echo
  cancelling. ESP-SR brings esp-dl, built though unused, and a cJSON of its own, held to
  the bindle's limit (`CMakeLists.txt`). Both builds fetch them all: fetched for one and
  not the other, they would be deleted and fetched again at each.
