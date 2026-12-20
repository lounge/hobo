<p align="center"><img src="img/hobo.png" alt="Hobo" width="280"></p>

# Hobo

A local voice assistant. A **bindle** (microphone, wake word, speaker) sends
what you say to **Hobo** (speech, LLM, home control), which answers.

- Hue and Plejd lights, Spotify on Sonos
- Weather, news, Wikipedia and sums
- Timers, alarms and reminders
- A camera: "what do you see?"
- Messages to other rooms: "tell the kitchen dinner is ready"
- A conversation it remembers

Plans and progress: [roadmap.md](roadmap.md).

## Quick start

1. `uv sync`
2. Start an OpenAI-compatible LLM server (LM Studio or Ollama) and set it under
   `[llm]` in `config/config.toml`. See **The model** under Settings.
3. Connect your home, skipping what you don't have:

   ```sh
   uv run hobo-hue-setup        # press the bridge button when asked
   uv run hobo-spotify-setup    # Spotify on Sonos
   uv run hobo-plejd-setup      # the Plejd mesh key
   ```

4. Start Hobo, then the bindle, in two terminals:

   ```sh
   uv run hobo                  # --dry-run for a pretend home
   uv run bindle
   ```

5. Say "hey hobo, turn on the kitchen lights".

The speech models download on the first run.

## What to say

| Say | What happens |
| --- | --- |
| "Hey hobo, ..." | Chimes and listens. You can talk over the chime. |
| "Hey hobo, ..." over a reply | Drops the reply and takes the new command. |
| "Stop", "never mind", "be quiet" | Falls silent until the wake word. |
| An answer to Hobo's question | No wake word needed. |
| "Thanks", "no thanks", "nothing else" | Stops listening. |
| "Play Free Bird by Lynyrd Skynyrd" | That song, by that artist. |
| "Move the music to the living room" | It plays on there and stops in every room it played in. "From the bedroom to the living room" moves only the bedroom's. |
| "Set a pasta timer for ten minutes" | A named timer. |
| "Remind me at seven to call mom" | A reminder. |
| "Wake me at 6:30 every weekday" | A recurring alarm. It rings until "stop". |
| "Make it recurring" | The alarm just set, every day. |
| "Alarm at 7, turn on the bedroom lights and call it wake up" | A named alarm that also turns on the lights. |
| "Cancel the 8 o'clock alarm", "cancel all alarms" | By name, time or days. Asks which if two fit. |
| "Turn off the lights in ten minutes" | Done then, without a word. |
| "What do you see?" | Answered from a picture taken now. |
| "Tell the kitchen dinner is ready" | Said by the bindle in the kitchen after a chime, once nobody is talking to it: "From the living room: dinner is ready". "Tell everyone" is every other room. |
| "Activate rude mode", "normal mode" | Same help, ruder words. Back in normal mode, Hobo forgets what was said before. |

## Settings

Everything is in `config/config.toml`, each line commented. Keys and tokens go
in `config/secrets.toml`, which is not in git. A setting spelt wrong or of the
wrong kind (`port = "8765"`) stops Hobo with the file it is in and what was
meant.

| Setting | What it does |
| --- | --- |
| `[llm] base_url`, `model` | The LLM server and model. |
| `[tts] voice` | Any Kokoro voice: `bf_emma` (British) as it comes, or `af_heart` (American). One whose name starts with `b` is British, and says its words the British way. |
| `[conversation] keep_listening` | Listen for another command after every reply. Noise can count as one. |
| `[conversation] pause_on_speech` | Hold a reply when you say "no", "wait" or "hobo" over it. |
| `[bindle] id` | The bindle's name. Each needs its own. |
| `[bindle] room` | Its room. See [The bindle's room](#the-bindles-room). |
| `[rooms]` | Any bindle's room by its id, over the one it says: a board moved needs no flashing. |
| `[bindle] echo_cancel` | Lets "stop" be heard over a reply. Off: only the wake word interrupts. |
| `[bindle] wake_word` | `"hey_hobo"`, `"hey_hobo.tflite"` (microWakeWord), or a model's path. |
| `[bindle] chime`, `[timers] ring`, `chime` | `false`, or a 16-bit WAV of your own. |
| `[bindle] camera` | A camera number, `true` for the first, or a picture's path. See [Camera](#camera). |
| `[weather]` | Your latitude and longitude. |
| `[music]` | Names for Spotify links: `dinner = "https://open.spotify.com/..."` |
| `[server] dashboard_port` | The [dashboard](#dashboard)'s port, 8767. `0` for none. |
| `[server] dashboard_host` | `"0.0.0.0"` shows the dashboard on your phone too. See [Hobo on the network](#hobo-on-the-network). |

**Give the model room.** The prompt is about 2600 tokens and LM Studio
defaults to a 4096 context. Hobo loads its models in LM Studio itself, the one
that talks with 16384 tokens (`[llm] context` for another number), and loads
them again if LM Studio restarts. Another server must be told: load the model
with 16384 and set `[llm] context` to match. Hobo warns at startup if it is short.

**The model** is Qwen3.5 35B A3B in its MLX build, for a Mac with room for its
20 GB. The one model both talks and looks. In LM Studio:

```sh
lms get https://huggingface.co/mlx-community/Qwen3.5-35B-A3B-4bit
```

Then make its `chat_template.jinja`, in
`~/.lmstudio/models/mlx-community/Qwen3.5-35B-A3B-4bit/`, start with the line
given under `[llm]` in `config/config.toml`. Without it the model thinks before
every answer, which costs a second or more: Hobo says so in its log and on the
dashboard. For a PC with a 16 GB graphics card there is the `feature/hobo-pc-qwen-8b`
branch, where `qwen3-8b` talks and `qwen3.5-9b` looks. It is kept as it was on
19 December 2026, without what came after.

## Features

### Timers

- They ring on the bindle they were set from. Timers and alarms ring until
  "stop" (at most `alarm_minutes`; `ring_times` gives a timer that many rings
  instead); reminders chime, then speak.
- "Every day", "weekdays", "weekends" or named days make one recurring, but
  only if you say so.
- Times are on a 24-hour clock: "at seven" is 07:00, "at nineteen" 19:00. "7 pm"
  and "seven in the evening" work too. With `clock = 12` under `[timers]`, "at
  seven" is the next seven o'clock, and a recurring alarm is in the morning unless
  you say "pm".
- An alarm at the same time on the same days replaces the old one.
- They survive a restart and a sleeping Mac. A missed one-off rings late; a
  recurring one missed by over an hour waits for its next day.

### Camera

Needs `camera` under `[bindle]` and a vision `model` under `[vision]`.

- **Mac:** leave it at `1`. That is the iPhone while Continuity Camera offers
  it, and the Mac's own camera otherwise.
- **The vision model stays loaded**, or a look takes ten seconds. It is the one
  that talks, unless `[vision] model` names another. Hobo keeps either loaded in
  LM Studio; another server must do so itself.
- **Privacy:** a picture is taken only when asked for, goes only to Hobo and the
  vision model, and is not kept.

### The bindle's room

Set `room` under `[bindle]` to the name its lights or Sonos speaker go by.
Commands that name no room are then for that room:

- "Turn on the lights" and "play some jazz" happen there.
- "Pause", "next" and the volume are for the music there, or wherever it plays.
- A room you name always wins. Music started there leaves its group, so
  "Metallica in the kitchen and Pink Floyd in the bedroom" plays both, and "jazz
  in the kitchen and the living room" plays the same jazz in step in both.
- "Tell the kitchen dinner is ready" is said by the bindle whose `room` is the
  kitchen, and says which room it is from. A bindle without a room goes by its `id`.

A board says the room `hobo-board-setup --room` gave it. Carried to another room,
it can be put there by its id under `[rooms]` in Hobo's `config.toml`, which wins
over what any bindle says:

```toml
[rooms]
"kitchen-board" = "Kitchen"
```

Hobo reads it as each bindle connects: cut the board's power and start it in the new
room, and it is there, with no flashing and no restart. The log says so:
`[kitchen-board] connected, in Kitchen ([rooms]: it says Bedroom)`.

### Dashboard

<http://127.0.0.1:8767> while Hobo runs, on Hobo's machine only, or on your
phone too: see [Hobo on the network](#hobo-on-the-network). It shows, live:

- the models, uptime and whether the page still hears Hobo, and a warning if
  the model thinks before it answers
- a chart of each turn's time to its first word (the last 25 on a phone)
- each bindle, how full its conversation is, and the conversation itself, with a
  ring of lights that shows what it is doing as a board's own ring does (see
  [the board's lights](firmware/README.md)), for the Mac's bindle too; and the
  bindles with a token of their own that are not connected, amber, or red when
  one was turned away for a wrong token and must be set up again
- the rooms, their lights and what the speakers play
- timers, alarms and reminders; point at one to see what it does
- the last turns, each opening to its timings and tool calls
- the log, filtered by level or words

It only shows: nothing can be changed through it. `d` switches dark mode. The
last 50 turns are kept in `config/turns.jsonl`; delete it to forget them. To
change the page, see [its README](packages/hobo/dashboard/README.md).

### Hobo on the network

Beyond its own machine Hobo is reached over TLS only, and only with its token,
so nobody else on the network can read the token or what is said, or pass for
Hobo. Hobo is its own certificate authority: the first time it listens beyond
its machine it makes `config/hobo-ca.pem`, which each device that reaches it
trusts once. The log says where it is, and its SHA-256 fingerprint.

First, on Hobo's machine, a long `token` under `[server]` in
`config/secrets.toml`:

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

**A bindle on another machine**

1. On Hobo's machine, under `[server]`: `host = "0.0.0.0"`.
2. Still there, give the bindle a token of its own: `uv run hobo-bindle-token
   <its id>` prints it, and keeps it under `[bindles]` in Hobo's
   `config/secrets.toml`.
3. On the bindle's, under `[bindle]`: `hobo_url = "wss://<hobo's machine>.local:8765"`
   (or its address, `wss://192.168.0.20:8765`), that token as `token` in its
   `config/secrets.toml`, and a copy of Hobo's `config/hobo-ca.pem` in its
   `config/` (or `ca` set to where it is).

A bindle on Hobo's own machine then uses `wss://localhost:8765`, and finds
`hobo-ca.pem` and Hobo's token itself. A bindle with the wrong token stops and
says so; one given a `ws://` address of another machine refuses to send the
token.

A bindle's own token lets in that bindle and nothing else: not the dashboard,
nor a bindle of another name. To shut out one that is lost or given away,
delete its line under `[bindles]`, or give its replacement a new one
(`hobo-bindle-token <id> --new`, or `hobo-board-setup --new-token`). Hobo
reads them as each bindle connects: it need not be restarted. A bindle with no
token of its own is still let in by Hobo's, as before there were any; once every
bindle has its own, change Hobo's `[server] token`, and a copy of it left on an
old board or machine opens nothing.

**A bindle on an ESP32-S3 board**

Its firmware, in `firmware/`, takes turns with Hobo as the Mac's bindle does,
and wakes to "Hey hobo" with `hey_hobo.tflite`, but does not read the board's
microphone or play its speaker yet: it joins the Wi-Fi, connects to Hobo and
says a recorded "Hey Hobo, what time is it?". Its ring of lights shows what it
is doing: cyan as it listens, a cyan light going round while Hobo works, white as
it speaks, violet as it waits for the answer to a question, amber when something
was not done or it cannot reach Hobo, and red when it must be set up again.
With `host = "0.0.0.0"` as above, `hobo-board-setup` puts it on a board over USB
with its settings, among them how bright its lights are (`--lights`, 0 to 100,
30 unless given; 0 is off): see [firmware/README.md](firmware/README.md).

**The dashboard on your phone**

1. On Hobo's machine, under `[server]`: `dashboard_host = "0.0.0.0"`.
2. Install Hobo's certificate on the phone, before opening the dashboard:
   until then the phone refuses the connection, and the page stays blank.
   Send it over by AirDrop or mail, as a `.cer`:

   ```sh
   openssl x509 -in config/hobo-ca.pem -outform der -out hobo-ca.cer
   ```

   Or open `https://<hobo's machine>.local:8767/hobo-ca.crt` in Safari and go
   past its warning. The login card links to it too, once you see it.
   - **iPhone:** Settings, *Profile Downloaded*, Install. Then Settings,
     General, About, Certificate Trust Settings: turn on Hobo's.
   - **Android:** Settings, Security, Encryption & credentials, Install a
     certificate, CA certificate, and pick the file.
   - **A Mac** (Hobo's own included, at `https://localhost:8767`): open
     `config/hobo-ca.pem` in Keychain Access and set it to *Always Trust*.
3. Open `https://<hobo's machine>.local:8767` (or its address), and give the
   token once. The browser keeps a cookie made from it, for 400 days or until
   the token changes. Hobo takes one try at a time and answers a wrong token
   slowly, so that it cannot be guessed.

The fingerprint the phone shows among the certificate's details should be the
one in Hobo's log. A browser on Hobo's own machine, at `localhost`, needs no
token. The certificate holds the addresses the machine had when Hobo started:
if its address changes, restart Hobo, or use the `.local` name.

A certificate authority a device trusts could vouch for any site to it.
Hobo's key for that is thrown away once it has signed `hobo-signer.pem`, which
can vouch only for home names (`.local`, `.lan`, `.home.arpa`) and private
addresses: a stolen one could not pass for your bank. Delete both files to
start over, and give every device the new `hobo-ca.pem`. Remove the old one
from each: they are named "Hobo on <machine>, <the day it was made>".

### Plejd

Plejd works over Bluetooth, so Hobo's machine must be in range of a Plejd
device. Run `hobo-plejd-setup` again after adding or renaming devices.

### Wake word

"Hey hobo" comes with the bindle as two models: `hey_hobo.onnx`
(openWakeWord) and `hey_hobo.tflite` (microWakeWord, what the ESP32-S3 bindle
wakes to; on the Mac, to compare). To train them again:

```sh
# About 28 GB downloaded, an hour or two
uv run tools/train_wake_word.py all --recordings me.m4a \
    --out packages/bindle/src/bindle/hey_hobo.onnx

# After the first: 6 GB more, half an hour. Its `test` compares the two.
uv run tools/train_micro_wake_word.py all \
    --out packages/bindle/src/bindle/hey_hobo.tflite
```

A board takes a new `hey_hobo.tflite` with its firmware: build it again and set
the board up with `--firmware`.

- `--recordings` helps a lot: you saying the phrase fifty times, with pauses.
  One file per person.
- Not for commercial use: part of the training data is CC BY-NC-SA.

## Without a microphone

```sh
uv run hobo-cli "turn off the kitchen lights"   # one command as text
uv run hobo-cli                                 # interactive prompt
uv run hobo-cli --dry-run -v "..."              # pretend home
uv run bindle --wav-in command.wav --wav-out reply.wav   # 16 kHz mono
```

## Development

```sh
uv run pytest                           # no hardware or network; the firmware's test where ESP-IDF is
uv run ruff check
uv run hobo-eval --model A --model B    # compare models on sample commands
uv run hobo-eval --rude                 # the same in rude mode
```

## Files

| File | Holds | In git |
| --- | --- | --- |
| `config/config.toml` | Settings | Yes |
| `config/secrets.toml` | Keys | No |
| `config/sonos_tokens.json` | The Spotify login | No |
| `config/plejd_site.json` | The Plejd lights and key | No |
| `config/memory.json` | What you asked it to remember | No |
| `config/timers.json` | Timers | No |
| `config/turns.jsonl` | The dashboard's last turns | No |
| `config/hobo-ca.pem` | The certificate devices trust Hobo by | No |
| `config/hobo-signer.pem` | Signs Hobo's certificate at each start | No |
| `models/` | The voice model | No |

`HOBO_CONFIG_DIR` moves the config folder, `HOBO_MODELS_DIR` the models.
