<p align="center"><img src="img/hobo.png" alt="Hobo" width="280"></p>

# Hobo

A local voice assistant. A **bindle** (microphone, wake word, speaker) sends
what you say to **Hobo** (speech, LLM, home control), which answers.

It can:

- Control Hue and Plejd lights, and play Spotify on Sonos.
- Tell you the weather, news headlines, Wikipedia facts and sums.
- Set timers, alarms and reminders.
- Look through the bindle's camera: "what do you see?"
- Hold a conversation and remember what was said.

What is done and what is planned: [roadmap.md](roadmap.md).

## Quick start

1. Install:

   ```sh
   uv sync
   ```

2. Start an OpenAI-compatible LLM server (LM Studio or Ollama). Set its address
   and model under `[llm]` in `config/config.toml`.

3. Connect your home. Run each once, and skip what you do not have:

   ```sh
   uv run hobo-hue-setup        # press the bridge button when asked
   uv run hobo-spotify-setup    # lets Hobo play your Spotify music on Sonos
   uv run hobo-plejd-setup      # fetches the Plejd mesh key
   ```

4. Run, Hobo first:

   ```sh
   uv run hobo                  # terminal 1
   uv run bindle                # terminal 2
   ```

5. Say "hey hobo, turn on the kitchen lights".

No lights or speakers? `uv run hobo --dry-run` uses a pretend home.

The speech models download themselves on the first run.

## What to say

| Say | What happens |
| --- | --- |
| "Hey hobo, ..." | It chimes and listens for a command. Go on talking over the chime if you like. |
| An answer to a question Hobo asked | No wake word needed. It chimes when it listens. |
| A command right after a reply | No wake word needed either, with `keep_listening`. |
| "Okay", "thanks", or nothing | It stops listening. |
| "No", "no thanks", "nothing else", "not now" to a question Hobo asked | It leaves it at that and stops listening. |
| "Stop", "shut up", "never mind", "be quiet" | It falls silent at once and stops listening, until the wake word. |
| "Hey hobo, ..." over a reply | It drops the reply and takes the new command. |
| "Set a timer for ten minutes" | A timer. Name it if you like: "a pasta timer". |
| "Remind me at seven to call mom" | A reminder. |
| "Wake me at 6:30 tomorrow" | An alarm. It rings until you say "stop". |
| "Wake me at 6:30 every weekday" | An alarm that comes back. "Every day", "on weekends", "every Monday and Thursday" too. |
| "Make it recurring" | The alarm just set comes back every day. |
| "Set a recurring alarm", then "7 pm every day" when it asks what time | The same in two steps. |
| "Remind me on Saturday at 10 to call mom" | A reminder on that day, within the week ahead. |
| "Remind me every Sunday at 8 to take out the trash" | A reminder that comes back; so can "turn on the lights every day at 7". |
| "Set an alarm for 7 every day and call it wake up" | An alarm named "wake up", shown by that name on the dashboard. "…, turn on the bedroom lights and call it wake up" also turns the lights on as it rings. |
| "How long is left?", "cancel the pasta timer" | Asks about a timer, or ends it. |
| "Cancel wake up", "cancel the 8 o'clock alarm", "cancel the weekday alarm", "cancel all alarms" | Ends one alarm by its time, its days or its name, or all of them. With two that fit, Hobo asks which. |
| "Turn off the bedroom lights in ten minutes" | Done then, without a word. |
| "What do you see?", "what am I holding?" | Answered from a picture taken at that moment. |
| "Activate rude mode" | It still does what you ask, with a groan, swearing and an insult or a threat, what it sees through the camera included. "Normal mode", "stop being rude" or "turn off rude mode" ends it, however the last is heard. |

## Settings

Everything is in `config/config.toml`. The section is given in brackets.

### LLM server `[llm]`

- **Give the model room.** The prompt is about 2600 tokens and LM Studio
  defaults to a context of 4096. Load the model with more:
  `lms load <model> --context-length 16384`. Hobo warns at startup when there
  is too little.
- `timeout_s` (30): how long to wait for an answer. Raise it for a model that
  loads slowly.
- `context`: the model's context size, for servers other than LM Studio, which
  is asked.

A long conversation loses its oldest half, so it never outgrows the context.

### Conversation `[conversation]`

- `follow_up` (on): after a reply that asks you something, listen for the
  answer without the wake word.
- `keep_listening` (off): listen for the next command after every reply,
  without the wake word. In a room full of sound, noise is then taken for a
  command.
- `keep_listening_limit`: how many commands in a row before the wake word is
  needed again.
- `keep_listening_s`: how long it listens for that next command to begin.
- `pause_on_speech`: hold the reply when you begin with "no", "wait" or "hobo".
  "No, turn on the kitchen lights" is then done without saying it twice. If you
  were talking to someone else, the reply plays on. You can pause after "no,
  wait": Hobo gives you a little longer to go on than it does after a command.

Without `pause_on_speech`, "no, ..." silences the reply; say what you meant
again when it is quiet. "Stop the music" or "cancel my alarm" said over a reply
is that whole command, not "the music". A "stop" that lands on a loud word can be missed: say
it again.

### Bindle `[bindle]`

- `id`: the name Hobo knows the bindle by, in its log and on the dashboard. A
  timer is said, and a picture taken, by the bindle of that name, so each needs
  its own. Without it, the machine's name.
- `echo_cancel`: takes Hobo's own voice out of what the microphone hears.
  With `false`, only the wake word interrupts a reply.
- `interrupt`: `false` switches interrupting off.
- `chime`: the sound as the bindle starts listening, the same two notes as
  before a reminder. `false` for none, or the path of your own 16-bit WAV file.
- `wake_threshold`: lower misses fewer calls, higher gives fewer false ones.
- `wake_word`: the path of another openWakeWord `.onnx` model, or
  `"hey_hobo.tflite"` for the same phrase as a microWakeWord model (below).
  The path of another `.tflite` model works too, with its `.json` beside it.
- `input_device`, `output_device`: the microphone and the speaker, by name or
  number. Without them, the system's own.
- `camera`: the camera's number, or the path of a picture to send in its
  place. See [Camera](#camera).
- `room`: the room the bindle is in. See [The bindle's room](#the-bindles-room).
- `speak_in_room`: `true` has the Sonos speaker in that room speak the replies.
  See [Replies on Sonos](#replies-on-sonos).

### Hobo `[server]`

- `host`, `port`: where Hobo listens for bindles. It listens to its own
  machine only, until `host` is `"0.0.0.0"`. See
  [A bindle on another machine](#a-bindle-on-another-machine).
- `token`: a password the bindles must give. It goes in `config/secrets.toml`.
- `dashboard_port` (8767): where the [dashboard](#dashboard) is. `0` for none.

### Weather, news and music

- `[weather]`: your `latitude` and `longitude`. Put them in
  `config/secrets.toml` to keep them out of git.
- `[news]`: the feeds the headlines are read from.
- `[music]`: names of your own for playlists and albums, each with its Spotify
  link: with `dinner = "https://open.spotify.com/playlist/..."`, "play dinner"
  plays it.

## Features

### Timers

- A timer rings on the bindle it was set from: two beeps, ten times over,
  then the words. An alarm rings the same until "stop", for at most
  `alarm_minutes`. A reminder has a chime before its words. Each waits for
  the reply under way to end.
- Anything set for a time of day can come back: "every day", "on weekdays",
  "on weekends" or named days. Hobo keeps it only if you said so ("every",
  "daily", "recurring", "on Mondays"); something set by how long ("every ten
  minutes") cannot. There can be several alarms; one set for the same time on
  the same bindle replaces the one there, if that rang once or on any of the
  same days, which is how "make it recurring" and "make it weekdays only"
  work. 7 on Mondays and 7 on Thursdays are two alarms. Cancelling one cancels
  all the days. An alarm that comes back is in the morning unless you say
  "pm".
- A timer or a reminder is said once. One that comes back and was missed by
  more than an hour, as Hobo was not running, waits for its next day; one
  that rings once is said late.
- "Stop" or "hey hobo, stop" silences it. After the wake word and another
  command it is said once more, with the chime and not the ring.
- "At seven" is the next seven o'clock, morning or evening, unless you say
  which: "7 pm", "seven in the morning", "at 7 tonight". "Tomorrow" counts
  when it is said of the time ("tomorrow at 7", not "to plan tomorrow's
  meeting"), and after midnight it means the morning ahead. The reply names
  the time it took.
- Timers that run out together are said side by side: one bindle in a long
  conversation does not hold up another's alarm, or a timer set to do
  something.
- Timers survive a restart. One that ran out meanwhile is said as soon as a
  bindle connects.
- "In two hours" is two hours, also on the night the clocks change. A timer
  that ran out while the machine slept rings within a second of its waking.
- `ring` under `[timers]`: `false` for the chime in place of the ring, or the
  path of your own 16-bit WAV file for one ring (at most five seconds of it).
  `ring_times` is how many times a timer rings, `alarm_minutes` how long an
  alarm at most rings.
- `chime` under `[timers]`, before a reminder: `false` for no chime, or the
  path of your own 16-bit WAV file (at most five seconds are played).

### Camera

Needs `camera` under `[bindle]` and a model that takes pictures as `model`
under `[vision]`.

- **On a Mac:** the camera is `1` while a nearby iPhone offers itself
  (Continuity Camera), and `0` once that is switched off on the phone or the
  phone is away. Leave it at `1`: a number no camera has at the moment means
  the last camera there is, so the Mac's own is used either way. macOS asks
  once whether the terminal may use it.
- **Keep both models loaded.** LM Studio otherwise unloads one to load the
  other, and a look takes ten seconds, not three. `lms load <vision model>`
  keeps it loaded.
- **Privacy:** a picture is taken only when a command asks for one. It goes to
  Hobo and the vision model, nowhere else, and is not kept.

A picture that comes out black is not sent; Hobo says it could not look.

### The bindle's room

Set `room` under `[bindle]` to the room the bindle is in, by the name its lights
or its Sonos speaker go by. What you ask for without naming a room is then meant
for that room:

- "Turn on the lights", "dim the lights" and a scene that several rooms have
  are that room's. "All the lights" is still all of them.
- "Play some jazz" starts there.
- "Pause", "next" and the volume are for the music in that room if it is on
  there, and otherwise for the music that is on elsewhere.
- "Turn off the lights in ten minutes" is done for the room it was said in.

A room you name is always the one meant. Music you start there plays in that
room alone: it leaves the rooms it was playing together with, and they play on.
"Play Metallica in the kitchen and Pink Floyd in the bedroom" plays each in its
room. "Stop the music in the living room" stops it there alone in the same way,
and "start the music in the living room" puts the room back with the others.
With no room named, "play some jazz" and "stop the music" are for all the rooms
that play together with yours.

### Replies on Sonos

Set `speak_in_room = true` under `[bindle]`, next to `room`, and the Sonos
speaker in that room speaks the replies. The music is turned down for the reply
and up again after.

- Only the wake word interrupts such a reply. "Stop" is not listened for.
- Hobo opens `audio_port` under `[server]` (8766) on the local network for the
  speaker to fetch the reply. The firewall may ask to allow it.
- If the room is not found, or the speaker is a Sonos S1, the bindle speaks as
  before. Hobo's log says why.

Try a room on its own:

```sh
uv run python -m hobo.clips "Living Room"
```

### Dashboard

While Hobo runs, <http://127.0.0.1:8767> shows the bindles and what each is
doing, what was last heard and answered and how long it took, the timers, the
home and the log, each as it changes.

- The bar at the top says which model answers, which model it sees with and
  which wake word model the bindles that are connected wake with, then how large
  the context of the model that answers is and how long Hobo has been up, and
  whether the page is still hearing from Hobo. Hobo writes at least every ten
  seconds; after 25 seconds of nothing the page says Hobo does not answer, and
  connects again.
- A chart across the top shows how long each of the last turns took to its first
  spoken word, with its two parts as lines under it (hearing the command, and
  the time from there), and the typical, the latest and the slowest in figures.
  A ring marks when the command was carried out, the light changed or the timer
  set, which is well before the reply begins; a turn that did nothing has none.
  The pointer on it shows the turn.
- Each bindle shows how full its conversation is, in tokens of the model's context
  with a mark where the oldest half is dropped, and whether rude mode is on.
- The button beside a bindle opens its conversation as the model is given it: the
  prompt, what was heard, what each tool answered and what Hobo said. Why it
  answered as it did is usually in there.
- What the speakers play is shown on its own: the title, who it is by, and the
  rooms that play it.
- The home is shown room by room: how many lights are on and whether music
  plays, and opened, each light with its brightness and the speaker with its
  volume. The lights follow at once; the speakers are asked every five seconds
  while the page is open.
- The tools the model is given are listed by name.
- Each timer, alarm and reminder shows by its icon what it is: one set by how
  long counts down, one set for a time of day shows that time and the days it
  comes back on, or the one day it rings. The pointer on one shows what it does
  then: the command it runs, or that it runs none and the words it says.
- Each turn has what was heard, the reply, its time to the first word, and a bar
  of where the time went, in the chart's colours: hearing it, from there to the
  first word, and the rest of the reply. A slow turn has a long bar.
- A click on a turn's time opens it: the same times in figures, with when the
  command was carried out, what each tool
  was asked, what it answered and how long it took, and the reply as it was
  first worded where rude mode said it otherwise.
- The log can be narrowed to warnings or errors, and to the lines with the words
  typed in its box ("kitchen stt").
- The last 50 turns are kept in `config/turns.jsonl`, so they are there again
  after a restart. They are what was said in the home: only you can read the
  file, and deleting it forgets them. Nothing is kept with `--dry-run` or
  without a dashboard.
- A part of the page that cannot show what Hobo sent it says so in its place;
  the rest is shown as ever.
- It only shows: nothing can be said or changed through it.
- It is served to Hobo's own machine and no other.
- `dashboard_port` under `[server]` moves it, and `0` switches it off.
- It follows the system's light or dark theme, and `d` switches between the two.

The page is built with React and [shadcn/ui](https://ui.shadcn.com) from
`packages/hobo/dashboard/`. The built page is in git, so Hobo needs no Node to
run; to change the page, see the README there.

### A bindle on another machine

1. On Hobo's machine, set `host = "0.0.0.0"` under `[server]`, and a `token`
   under `[server]` in `config/secrets.toml`. Hobo refuses to listen beyond its
   own machine without one.
2. On the bindle's machine, set `hobo_url` under `[bindle]` to Hobo's address,
   such as `ws://192.168.0.20:8765` (or give it as `uv run bindle --hobo ...`),
   and the same `token` under `[bindle]` in its `config/secrets.toml`. A
   bindle whose token Hobo does not take stops and says so: trying again would
   not change it.

### Plejd

Plejd lights are controlled over Bluetooth: Hobo's machine must be within range
of at least one Plejd device. Run `hobo-plejd-setup` again after adding or
renaming devices in the Plejd app.

### Wake word

The wake word is "hey hobo". Its model comes with the bindle, so a new machine
needs nothing more.

To train it again:

```sh
uv run tools/train_wake_word.py all --recordings me.m4a \
    --out packages/bindle/src/bindle/hey_hobo.onnx
```

- Downloads about 28 GB into `models/wake-word-training/` and takes an hour or
  two.
- `--recordings` is optional and helps a great deal: one file of you saying the
  phrase fifty times, with a pause after each. Give one per person.
- The model may not be used commercially: part of its training data is
  licensed CC BY-NC-SA.

A second model of the same phrase comes with the bindle: `hey_hobo.tflite`, a
[microWakeWord](https://github.com/kahrendt/microWakeWord) model, the kind a
microcontroller such as an ESP32-S3 can run. It is there to be compared with
the first one. `wake_word = "hey_hobo.tflite"` under `[bindle]` wakes the
bindle with it, run as the board would run it.

To train that one again, on the clips the command above has made:

```sh
uv run tools/train_micro_wake_word.py all \
    --out packages/bindle/src/bindle/hey_hobo.tflite
```

- Downloads about 6 GB more, keeps about 35 GB in
  `models/wake-word-training/micro/` and takes half an hour.
- Its `test` step plays the model the same voices and the same hours of talk
  as `train_wake_word.py test` plays the first one, and prints the two side by
  side.
- `hey_hobo.json` beside the model is what ESPHome's `micro_wake_word` asks
  for. Its `tensor_arena_size` is a guess until a board has loaded the model.
- The same licence applies.

## Without a microphone

```sh
uv run hobo-cli "turn off the kitchen lights"   # one command as text
uv run hobo-cli                                 # interactive prompt
uv run hobo-cli --dry-run -v "..."              # pretend home, nothing real changes
uv run bindle --wav-in command.wav --wav-out reply.wav   # a 16 kHz mono recording as speech
```

## Development

```sh
uv run pytest                           # the tests; no hardware or network needed
uv run ruff check                       # the linter
uv run hobo-eval --model A --model B    # compare models: accuracy and speed
uv run hobo-eval --rude                 # the same commands with rude mode on
```

Hobo prints one timing line per command.

## Files

| File | Holds | In git |
| --- | --- | --- |
| `config/config.toml` | Settings | Yes |
| `config/secrets.toml` | Keys | No |
| `config/sonos_tokens.json` | The Spotify login, from `hobo-spotify-setup` | No |
| `config/plejd_site.json` | The Plejd lights and their key, from `hobo-plejd-setup` | No |
| `config/memory.json` | What you asked it to remember | No |
| `config/timers.json` | Timers | No |
| `config/turns.jsonl` | The last turns the dashboard shows | No |
| `models/` | The voice model | No |

`HOBO_CONFIG_DIR` moves the config folder and `HOBO_MODELS_DIR` the voice
model's.
