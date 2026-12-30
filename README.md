<p align="center"><img src="img/hobo.png" alt="Hobo" width="280"></p>

# Hobo

A local voice assistant. A **bindle** (microphone, wake word, speaker) sends what you say
to **Hobo** (speech, LLM, home control), which answers: Hue and Plejd lights, Spotify on
Sonos, weather, news, Wikipedia, sums, timers, alarms and reminders, the iCloud calendar,
a camera ("what do you see?"), messages to other rooms and to your phone, a chat with it
from the phone through a Telegram bot of its own, and a conversation it remembers.

The other docs:

- [roadmap.md](roadmap.md): what is done, tried and dropped, and still to come
- [firmware/README.md](firmware/README.md): the bindle on an ESP32-S3 board
- [packages/hobo/dashboard/README.md](packages/hobo/dashboard/README.md): changing the
  dashboard's page
- [CLAUDE.md](CLAUDE.md): the architecture, and the rules for changing the code

## Quick start

1. `uv sync`
2. Start an OpenAI-compatible LLM server (LM Studio or Ollama) and set it under `[llm]` in
   `config/config.toml`: see [The model](#the-model).
3. Connect what you have:

   ```sh
   uv run hobo-hue-setup        # press the bridge button when asked
   uv run hobo-spotify-setup    # Spotify on Sonos
   uv run hobo-plejd-setup      # Plejd's mesh key; again after adding or renaming devices
   uv run hobo-icloud-setup     # the calendar
   uv run hobo-telegram-setup   # write to Hobo from the phone, and send to it
   ```

   iCloud needs an app-specific password made first, and Telegram a bot made with
   @BotFather: see [Calendar](#calendar) and [Telegram](#telegram) for the steps. Plejd is
   Bluetooth: Hobo's machine must be in range of a Plejd device. Hue and Sonos may come
   later: see [When something goes away](#when-something-goes-away).
4. In two terminals: `uv run hobo` (`--dry-run` for a pretend home), then `uv run bindle`.
5. Say "hey hobo, turn on the kitchen lights". The speech models download on the first run.

## What to say

| Say | What happens |
| --- | --- |
| "Hey hobo, ..." | Chimes and listens; you can talk over the chime. Over a reply, drops it for the new command. |
| "Stop", "never mind", "be quiet" | Silent until the wake word. "Stop the music" over a reply is that command; so is what follows a "no" or a "wait" said apart ("no, the kitchen"). Run into what follows ("no problem", "wait for me") it is talk in the room. |
| An answer to Hobo's question | No wake word needed. |
| "Thanks", "no thanks", "nothing else" | Stops listening. |
| "Play Free Bird by Lynyrd Skynyrd" | That song, by that artist. |
| "Move the music to the living room" | Plays on there and stops in every room it played in; "from the bedroom to ..." moves only the bedroom's. |
| "Set a pasta timer for ten minutes" | A named timer. With something to do as well, it rings and does it. |
| "Remind me at seven to call mom" | A reminder. With something to do as well ("... and turn off the lights then"), it chimes, says it and does it; another request after it ("... and set an alarm for 8") is its own. |
| "Wake me at 6:30 every weekday" | A recurring alarm, ringing until "stop". "Make it recurring": the alarm just set, every day. "Make the alarm turn on the bedroom lights": the same alarm, on its days, with the days it skips. |
| "Alarm at 7, turn on the bedroom lights and call it wake up" | A named alarm that also turns on the lights. |
| "Set an alarm for 7 and turn on the bedroom lights" | The alarm, and the lights now: "and" alone is for now. "... It should turn on the bedroom lights" ("then", "to turn on", "have it") is the alarm's to do as it rings, and not done now as well. |
| "Cancel the 8 o'clock alarm", "cancel all alarms" | By name, time or days; asks which if two fit. "All my alarms" leaves the timers and reminders, and "all my timers" the rest; "except the 8 o'clock one" keeps that one; "every day" is the alarm that rings each day, not all of them. All of them only when you say "all", "both" or "every". |
| "Rename the go to school alarm to go to bed", "call it go to school" | Any timer, alarm or reminder, by its name, time or days, or the one just set; the rest stays as it was, the days it skips too. |
| "Change the 7 o'clock alarm to 8", "make the bedroom alarm turn on the lights" | From any room, or the Telegram chat: it still rings in the room it was set in. If two rooms have one that fits, it asks which; say the room. "Move tomorrow's alarm to 8", of a recurring one, is asked about, as it would change every day. |
| "No alarm tomorrow", "skip Friday's alarm" | A recurring alarm skips that one day and rings on the others; "set an alarm for 7 tomorrow" brings the day back. "Cancel the Friday alarm", of one that rings on Fridays alone, cancels it. |
| "Turn off the lights in ten minutes" | Done then, without a word. |
| "What do you see?" | Answered from a picture taken now, through this bindle's camera. |
| "What do you see in the bedroom?", "is anyone in the kitchen?" | Through the camera of the bindle in that room, from any bindle or the Telegram chat. Of rooms named alike, "Bedroom 1" or "bedroom one" is that one, and "the bedroom" is asked which, unless one alone has a camera. |
| "What was in the photo I sent?" | The last picture sent to the Telegram bot, within the hour, from any bindle. |
| "What's on tomorrow?", "Am I free on Friday?", "What was on last week?" | The calendar's events that day, times and titles; with nothing still to come, the next ones after it. Before 5 am "tomorrow" is the day about to begin, for alarms and the weather too. |
| "When is the dentist?" | Found by its title in the coming 90 days, with where and its notes. |
| "Add lunch with Anna on Friday at 12" | Added to the calendar, and the day, date and time said back. No time: all day. |
| "Send that to my phone", "text me the door code 4411" | A message from Hobo's Telegram bot: the reply before (with the page's address, if it was a page or article), or what you said. "Look up Africa and send it to my phone": what was found. |
| "Take a picture and send it to my phone" | The picture, now, with what it shows; "from the bedroom" through that room's camera. After "what do you see?", "send that to my phone" sends the picture and what was seen. |
| "Tell the living room dinner is ready" | Said in the kitchen: the living room's bindle chimes and says "From the kitchen: dinner is ready" once nobody is talking to it. "Tell everyone": every other room. |
| "Activate rude mode", "normal mode" | Same help, ruder words. Normal mode forgets what was said before. |

## Settings

`config/config.toml` has every setting, each commented. Keys and tokens go in
`config/secrets.toml` (not in git).

- A key or token in `config.toml` stops Hobo, and a bindle, saying to move it. Hobo warns
  of a `secrets.toml` others on the machine may read.
- A setting misspelt or of the wrong type (`port = "8765"`) stops Hobo, or the bindle,
  naming the file and what was meant; so does a bindle's token under `[bindles]` that is
  none (`kitchen = 123`).
- The setup commands (`hobo-hue-setup`, `hobo-icloud-setup`, `hobo-telegram-setup`,
  `hobo-bindle-token`, `hobo-board-setup`) write `secrets.toml` anew: its values are kept,
  its comments and blank lines are not. A setup left with Ctrl-C stops there, and keeps
  what it had saved before.

### The model

Qwen3.5 35B A3B, MLX build, for a Mac with 20 GB to spare. The one model talks and looks:

```sh
lms get https://huggingface.co/mlx-community/Qwen3.5-35B-A3B-4bit
```

Start its `chat_template.jinja` (in `~/.lmstudio/models/mlx-community/Qwen3.5-35B-A3B-4bit/`)
with the line given under `[llm]` in `config.toml`, or it thinks a second or more before
every answer (the log and dashboard say so).

The prompt is about 2600 tokens, and LM Studio defaults to a 4096 context. Hobo loads its
models in LM Studio itself, with 16384 (`[llm] context`), and again if LM Studio restarts.
Another server must load the model with that much itself, and `[llm] context` match it;
Hobo warns at startup if it is short.

For a PC with a 16 GB graphics card: the `feature/hobo-pc-qwen-8b` branch (`qwen3-8b` talks,
`qwen3.5-9b` looks), kept as it was on 19 December 2026.

## Features

### Timers

- They ring on the bindle they were set from: timers and alarms until "stop" (at most
  `alarm_minutes`, or `ring_times` rings for a timer), reminders with a chime, then words.
- Recurring only if you say so: "every day", "weekdays", "weekends" or named days.
- A 24-hour clock: "at seven" is 07:00, "at nineteen" 19:00; "7 pm" and "seven in the
  evening" work too, and Hobo says times so ("nine o'clock", "eighteen thirty", "twenty-one
  oh five"). With `[timers] clock = 12`, "at seven" is the next seven o'clock, a recurring
  alarm is in the morning unless you say "pm", and Hobo says "seven PM".
- An alarm at the same time on the same days replaces the old one; one set once for when a
  recurring alarm already rings that day is not set.
- "12 tonight" and "12 midnight" are 00:00. One that rings once on another day is listed
  with its day, and can be cancelled by it ("cancel the Sunday reminder").
- They survive a restart and a sleeping Mac: a missed one-off rings late, a recurring one
  missed by over an hour waits for its next day. They keep their time by the clock: one at
  02:30 every day rings at 03:00 on the night the clocks skip 02:30, and at 02:30 after.
- Cancelled from another room as it rings, an alarm falls quiet within half a second.
- After the first alarm of a morning (one set for before noon), once it is stopped or said,
  the bindle chimes and tells the day's events and the weather, as far as Hobo has the
  calendar and the weather. "Stop" ends it. `[timers] morning_summary = false` leaves it out.
  "What's my day like?" or "the morning summary" asks for the same at any time, "... tomorrow"
  for the next day.

### Calendar

The calendar is iCloud's, over CalDAV.

1. Make an app-specific password for Hobo at [account.apple.com](https://account.apple.com)
   (Sign-In and Security, App-Specific Passwords).
2. Run `uv run hobo-icloud-setup`. It asks for the Apple ID and that password and tries
   them on iCloud, then which calendars Hobo reads (all of them, unless you choose) and
   which one it adds to. They are kept under `[icloud]` in `secrets.toml` once all are
   answered. Run it again to change any of them: Enter keeps each answer.

- Hobo keeps the coming week, read every five minutes and just after an event is added:
  questions about it are answered at once, later days in about a second.
- Hobo works out the day, not the model: "Friday", "the 3rd", "next week"; "the 30th" is
  the next there is (30 March, said on 31 January), "29 February" the next leap year's.
- Of a day it says times and titles; where and the notes only for an event asked about by
  name, as anyone in the room hears it.
- While iCloud cannot be reached it is tried after 30 s, then less often, every five
  minutes at most, and read again once it answers.
- Moving or removing an event is done on the phone, for now.

### Telegram

Hobo has a Telegram bot of its own. Write to it from the phone as you would speak to a
bindle ("turn off the kitchen lights", "what's on tomorrow?"), and it answers there; "send
that to my phone" comes there too. It needs no port opened at home: Hobo asks Telegram
for what has come, over HTTPS.

1. In Telegram, write `/newbot` to @BotFather, give the bot a name and a username, and
   copy the token it gives you.
2. Run `uv run hobo-telegram-setup` with Hobo stopped. It tries the token, then asks you
   to press Start in the bot's chat on the phone, and asks whether the message that came
   is yours. The token and your Telegram id are kept under `[telegram]` in
   `secrets.toml`, and the bot sends you a message to show it works. Run it again to
   change them: Enter keeps each answer.

- The bot answers you alone, by your Telegram id, which nobody else can send as. Anyone
  else who finds it gets no answer, and is named once in the log.
- A chat is a conversation of its own, not a bindle's, and is in no room: "turn off the
  lights" is asked "which room?". A timer set from it rings on whichever bindle is there.
- "What do you see?" looks through the one bindle with a camera, or asks which room when
  there are more, and the picture comes with what was seen.
- A picture sent to it is looked at by the vision model, with its caption as the question
  ("what is this?", "translate it"); sent alone, it is asked what it is. The last picture
  sent is kept in memory for an hour, never on disk: "what was in the photo I sent?", said
  to any bindle, looks at it. A sticker it cannot read.
- A voice message is heard by Hobo's own speech-to-text, the bindles' Whisper, and
  answered in Hobo's voice, with what it heard ("Heard: turn off the kitchen lights") and
  the reply written under it. A voice message is a command: one over a minute long is not
  heard, for the bindles wait while it is.
- A message that came while Hobo was away for more than a minute is not done, and it says
  so: "turn on the lights", sent hours ago, is not meant now.

Bot chats are not end-to-end encrypted, as iMessage is: Telegram keeps what passes
through them, the camera's pictures sent to the phone too.

### Camera

Needs `[bindle] camera` and `[vision] model` (the model that talks, unless it names
another). On a Mac leave it at `1`: the Mac's own camera, whether or not an iPhone offers
itself through Continuity Camera. The vision model must stay loaded, or a look takes ten
seconds: Hobo keeps it loaded in LM Studio; another server must do so itself.

A picture is taken only when asked for. It goes only to Hobo and the model, and to your
phone through Telegram when you ask for that. Hobo does not keep it: the last one stays
in memory for the command after ("send that to my phone").

`camera` may be a picture's path instead, for trying it without one: it is sent as the
camera's pictures are, a JPEG at most 768 pixels on its longer side.

### The bindle's room

Set `[bindle] room` to the name its lights or Sonos speaker go by, and commands that name no
room are for there: "turn on the lights", "play some jazz", and "pause", "next" and the
volume (or wherever the music plays). A room you name wins, and music started there leaves
its group: "Metallica in the kitchen and Pink Floyd in the bedroom" plays both, "jazz in the
kitchen and the living room" the same jazz in step. "Tell the kitchen ..." is said by the
bindle whose `room` is the kitchen; a bindle without a room goes by its `id`.

`[rooms]` in Hobo's `config.toml` sets any bindle's room by its id, over the one it says
(a board says the one `hobo-board-setup --room` gave it). Hobo reads it as each bindle
connects, so a board carried to another room only needs starting up there: no flashing, no
restart.

```toml
[rooms]
"kitchen-board" = "Kitchen"
```

The log says so: `[kitchen-board] connected, in Kitchen ([rooms]: it says Bedroom)`.

### Dashboard

<http://127.0.0.1:8767> while Hobo runs; on your phone, see
[Hobo on the network](#hobo-on-the-network). Live and read-only, it shows:

- the models and uptime, and a warning if the model thinks before answering
- a chart of each turn's time to its first word (a bindle's: the Telegram chat says
  nothing aloud)
- each bindle with its conversation, how long it has been connected, and its ring of
  lights as a board shows it
- the bindles with a token of their own that are not connected, and the last hello as one
  that was turned away for a wrong token (when, from where, how often). Anyone on the
  network can send one: if it was the board, its own lights are red, and it needs setting
  up again
- the rooms' lights and music, the timers, and the calendar's coming week (an event's
  place and notes when pointed at). Timers, Playing and Calendar show only while they have
  something in them
- the Telegram chat beside the bindles, with its conversation, whether it is answering,
  and what keeps it from Telegram, if anything
- the last turns with their timings and tool calls, the chat's too, and the log

`d` switches dark mode. The last 50 turns are kept in `config/turns.jsonl`; delete it to
forget them. To change the page, see the
[dashboard's README](packages/hobo/dashboard/README.md).

### Hobo on the network

Beyond its own machine Hobo speaks TLS only and asks for its token, so nobody else on the
network can read the token or what is said, or pass for Hobo. It is its own certificate
authority: the first time it listens beyond its machine it makes `config/hobo-ca.pem`,
which each device trusts once; the log says where it is, with its SHA-256 fingerprint.

First, on Hobo's machine, a long `token` under `[server]` in `config/secrets.toml`:

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

#### A bindle on another machine

1. On Hobo's machine: `host = "0.0.0.0"` under `[server]`, and `uv run hobo-bindle-token
   <its id>`, which prints the bindle's own token and keeps it under `[bindles]` in
   `config/secrets.toml`.
2. On the bindle's: `hobo_url = "wss://<hobo's machine>.local:8765"` (or its address)
   under `[bindle]`, that token as `token` in its `config/secrets.toml`, and a copy of
   Hobo's `config/hobo-ca.pem` in its `config/` (or `ca` naming it).

A bindle on Hobo's own machine uses `wss://localhost:8765`, and finds `hobo-ca.pem` and
Hobo's token itself. A bindle with a wrong token stops and says so; one given a `ws://`
address of another machine refuses to send its token. A `hobo_url` that can never work
(not `ws://` or `wss://`, no host, a bad port) stops it at once, saying what to put right;
one that does not answer yet is tried every 2 s.

A bindle's own token lets in that bindle alone: not the dashboard, nor a bindle of another
name. To shut one out, delete its line under `[bindles]`, or give its replacement a new one
(`hobo-bindle-token <id> --new`, `hobo-board-setup --new-token`); Hobo needs no restart. A
bindle without a token of its own still gets in with Hobo's `[server] token`: once every
bindle has its own, change that, and copies left on old machines open nothing.

#### A bindle on an ESP32-S3 board

Its microphone and speaker are written, but not yet run on a board. With `host = "0.0.0.0"`
as above, `hobo-board-setup` puts it on a board over USB, and refuses an address of Hobo's
that its certificate cannot be for: see
[Build, and put it on a board](firmware/README.md#build-and-put-it-on-a-board). After that it
takes new firmware from Hobo over Wi-Fi: see
[Updates over Wi-Fi](firmware/README.md#updates-over-wi-fi).

#### The dashboard on your phone

1. On Hobo's machine: `dashboard_host = "0.0.0.0"` under `[server]`.
2. Install Hobo's certificate on the phone first, or it refuses the connection and the page
   stays blank. Send it over by AirDrop or mail as a `.cer`:

   ```sh
   openssl x509 -in config/hobo-ca.pem -outform der -out hobo-ca.cer
   ```

   Or open `https://<hobo's machine>.local:8767/hobo-ca.crt` in Safari, past its warning
   (the login card links to it too).
   - **iPhone:** Settings, *Profile Downloaded*, Install. Then Settings, General, About,
     Certificate Trust Settings: turn on Hobo's.
   - **Android:** Settings, Security, Encryption & credentials, Install a certificate, CA
     certificate.
   - **A Mac** (Hobo's own too, at `https://localhost:8767`): open `config/hobo-ca.pem` in
     Keychain Access and set it to *Always Trust*.
3. Open `https://<hobo's machine>.local:8767` and give the token once: the browser keeps a
   cookie of its own for 400 days, until it is forgotten or the token changes. A browser at
   `localhost` needs none.
   - `uv run hobo-logins` lists the browsers let in (when, from where, which browser), and
     `--forget 2` or `--forget-all` shuts them out, while Hobo runs too.
   - Wrong tokens are answered slowly, one try at a time from each address, and logged with
     it.

#### Checking Hobo's certificate, and starting over

The fingerprint among the certificate's details should be the one `uv run
hobo-certificate` prints on Hobo's machine (its log says it too), not one shown on a page,
which a machine passing for Hobo could show as well. The certificate holds the machine's
addresses when Hobo started: if they change, restart Hobo, or use the `.local` name.

The authority's own key is thrown away once it has signed `hobo-signer.pem`, which vouches
only for home names (`localhost`, `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`) and
the addresses of the networks Hobo's machine was on when it was made (an address under
`host` too): stolen, it could not pass for your bank, nor for a machine on another network.

- One made before December 2026 vouches for every private address, Tailscale's
  (100.64.0.0/10) among them.
- On a new network Hobo is reached by its `.local` name, and says which addresses it cannot
  vouch for.
- To start over, move both files away, give every device the new `hobo-ca.pem`, and remove
  the old one from each ("Hobo on <machine>, <the day it was made>").
- With `hobo-signer.pem` there and `hobo-ca.pem` moved away alone, Hobo does not start, and
  says to put it back: it would have made a new authority, and every device would need it.

### Wake word

"Hey hobo" comes as `hey_hobo.onnx` (openWakeWord) and `hey_hobo.tflite` (microWakeWord,
what the ESP32-S3 board wakes to). To train them again:

```sh
# About 28 GB downloaded, an hour or two. --recordings helps a lot: you saying the phrase
# fifty times, with pauses, one file per person.
uv run tools/train_wake_word.py all --recordings me.m4a \
    --out packages/bindle/src/bindle/hey_hobo.onnx

# After the first: 6 GB more, half an hour. Its `test` compares the two.
uv run tools/train_micro_wake_word.py all \
    --out packages/bindle/src/bindle/hey_hobo.tflite
```

A board takes a new `hey_hobo.tflite` with its firmware (`hobo-board-setup --firmware`).
Not for commercial use: part of the training data is CC BY-NC-SA.

### When something goes away

- **Plejd** out of range, as on a Mac carried out of the house: its lights are said to be
  out of reach, and are connected to again within a minute of being back.
- **Hue**: a bridge away as Hobo starts, or lost while it runs, is connected to again
  every 30 s (found by mDNS where its address changed, with `[hue] bridge_id`), its lights
  said to be out of reach meanwhile.
- **Sonos** speakers are looked for every 5 minutes, and at once for a room asked for that
  has none, or a speaker that does not answer: one given a new address is found there by
  the command it failed.
- **The model server** down: Hobo says "Something went wrong." in its own voice (a board's
  lights amber).
- **A bindle's microphone** that stops (unplugged, the device gone), or hears nothing at
  all for 2 s (muted, or macOS no longer lets the terminal use it: System Settings >
  Privacy & Security > Microphone): the bindle says so once, and opens it again until it
  is back.
- **Echo cancelling** that fails is said once and done without: then only the wake word
  cuts a reply off.

## Without a microphone

```sh
uv run hobo-cli "turn off the kitchen lights"   # one command as text
uv run hobo-cli                                 # interactive prompt
uv run hobo-cli --dry-run -v "..."              # pretend home
uv run bindle --wav-in command.wav --wav-out reply.wav   # 16 kHz mono
```

With `--wav-in`, the run ends after the reply to its own command, whatever Hobo says
unasked meanwhile. A recording at another rate is refused with how to make one: on a Mac,
`afconvert -f WAVE -d LEI16@16000 -c 1 in.m4a command.wav`.

## Development

```sh
uv run pytest                           # no hardware or network; the firmware's test where ESP-IDF is
uv run pytest -m "not qemu"             # without the firmware under QEMU: a minute, not three
uv run ruff check
uv run hobo-eval --model A --model B    # compare models on sample commands; --rude for rude mode
```

What CI on GitHub runs (`.github/workflows/ci.yml`), and the other commands for working on
the code, are under [Commands](CLAUDE.md#commands) in CLAUDE.md.

## Files

In `config/` (`HOBO_CONFIG_DIR` moves it), only `config.toml` is in git. The voice model is
in `models/` (`HOBO_MODELS_DIR`). The rest of `config/`:

| File | Holds |
| --- | --- |
| `secrets.toml` | keys and tokens |
| `sonos_tokens.json` | the Spotify login |
| `plejd_site.json` | the Plejd lights and key |
| `memory.json` | what you asked it to remember |
| `timers.json` | the timers, alarms and reminders |
| `turns.jsonl` | the dashboard's last turns |
| `logins.json` | the browsers let into the dashboard (`hobo-logins`) |
| `hobo-ca.pem` | the certificate devices trust Hobo by |
| `hobo-signer.pem` | signs Hobo's certificate at each start |
