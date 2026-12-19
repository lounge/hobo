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
| "Activate rude mode", "normal mode" | Same help, ruder words. |

## Settings

Everything is in `config/config.toml`, each line commented. Keys and tokens go
in `config/secrets.toml`, which is not in git.

| Setting | What it does |
| --- | --- |
| `[llm] base_url`, `model` | The LLM server and model. |
| `[tts] voice` | Any Kokoro voice: `bf_emma` (British) as it comes, or `af_heart` (American). One whose name starts with `b` is British, and says its words the British way. |
| `[conversation] keep_listening` | Listen for another command after every reply. Noise can count as one. |
| `[conversation] pause_on_speech` | Hold a reply when you say "no", "wait" or "hobo" over it. |
| `[bindle] id` | The bindle's name. Each needs its own. |
| `[bindle] room` | Its room. See [The bindle's room](#the-bindles-room). |
| `[bindle] echo_cancel` | Lets "stop" be heard over a reply. Off: only the wake word interrupts. |
| `[bindle] wake_word` | `"hey_hobo"`, `"hey_hobo.tflite"` (microWakeWord), or a model's path. |
| `[bindle] chime`, `[timers] ring`, `chime` | `false`, or a 16-bit WAV of your own. |
| `[bindle] camera` | A camera number or a picture's path. See [Camera](#camera). |
| `[weather]` | Your latitude and longitude. |
| `[music]` | Names for Spotify links: `dinner = "https://open.spotify.com/..."` |
| `[server] dashboard_port` | The [dashboard](#dashboard)'s port, 8767. `0` for none. |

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

### Dashboard

<http://127.0.0.1:8767> while Hobo runs, on Hobo's machine only. It shows,
live:

- the models, uptime and whether the page still hears Hobo, and a warning if
  the model thinks before it answers
- a chart of each turn's time to its first word
- each bindle, how full its conversation is, and the conversation itself
- the rooms, their lights and what the speakers play
- timers, alarms and reminders; point at one to see what it does
- the last turns, each opening to its timings and tool calls
- the log, filtered by level or words

It only shows: nothing can be changed through it. `d` switches dark mode. The
last 50 turns are kept in `config/turns.jsonl`; delete it to forget them. To
change the page, see [its README](packages/hobo/dashboard/README.md).

### A bindle on another machine

1. On Hobo's machine, under `[server]`: `host = "0.0.0.0"`, and a `token` in
   `config/secrets.toml`.
2. On the bindle's, under `[bindle]`: `hobo_url = "ws://192.168.0.20:8765"`,
   and the same `token` in its `config/secrets.toml`.

A bindle with the wrong token stops and says so.

### Plejd

Plejd works over Bluetooth, so Hobo's machine must be in range of a Plejd
device. Run `hobo-plejd-setup` again after adding or renaming devices.

### Wake word

"Hey hobo" comes with the bindle as two models: `hey_hobo.onnx`
(openWakeWord) and `hey_hobo.tflite` (microWakeWord, as an ESP32-S3 would run
it, kept to compare). To train them again:

```sh
# About 28 GB downloaded, an hour or two
uv run tools/train_wake_word.py all --recordings me.m4a \
    --out packages/bindle/src/bindle/hey_hobo.onnx

# After the first: 6 GB more, half an hour. Its `test` compares the two.
uv run tools/train_micro_wake_word.py all \
    --out packages/bindle/src/bindle/hey_hobo.tflite
```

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
uv run pytest                           # no hardware or network needed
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
| `models/` | The voice model | No |

`HOBO_CONFIG_DIR` moves the config folder, `HOBO_MODELS_DIR` the models.
