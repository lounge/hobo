# CLAUDE.md

Hobo is a local voice assistant. A **bindle** (microphone, wake word, speaker) streams
audio over a WebSocket to **Hobo** (speech-to-text, LLM, home control, text-to-speech).
`README.md` covers usage; `roadmap.md` what is done, tried and open.

## Commands

A uv workspace on Python 3.12, with one virtual environment at the root.

```sh
uv sync
uv run pytest -m "not qemu"                          # ~50 s, no hardware or network
uv run pytest                                        # with the firmware under QEMU, ~3 min
uv run pytest packages/hobo/tests/test_llm.py -k rude_mode
uv run ruff check                                    # line length 100
uv run basedpyright                                  # standard mode, against its baseline

uv run hobo --dry-run                                # pretend home; needs the LLM server and speech models
uv run bindle                                        # start Hobo first
uv run bindle --wav-in command.wav --wav-out reply.wav
uv run hobo-cli --dry-run -v "turn off the kitchen lights"
uv run hobo-eval --model A --model B                 # --rude for rude mode
```

The ESP32-S3 firmware is C on ESP-IDF 5.5.7, outside the workspace (`firmware/README.md`
installs it):

```sh
. ~/esp/esp-idf-v5.5.7/export.sh
(cd firmware && idf.py build merge-bin)              # for hobo-board-setup --firmware
uv run firmware/qemu.py qemu-bindle                  # Hobo at host = "0.0.0.0"; type wake or say
```

`uv run pytest` also runs `firmware/tests/test_firmware.py` where ESP-IDF and its QEMU
are installed (it builds the firmware first), and skips it elsewhere;
`test_firmware_on_host.py` builds `bindle.c` for this machine with `cc` and puts it through
`protocol.cases` in under a second, and `test_firmware_sound.py` puts `sound.c` through
reads that fail and codecs that do not answer. A test that runs past 60 s fails
(`pytest-timeout`).
CI on GitHub (`.github/workflows/ci.yml`) runs all of it on Linux, basedpyright, the
dashboard's lint, tests and build, and the firmware in Espressif's image. Each job that
runs tests sums them up on the run's page: Vitest by itself, pytest by `conftest.py`.

basedpyright fails on a type error not in `.basedpyright/baseline.json`, which holds what
was there when it came in. Code moved to another file shows its errors as new: once they
are seen to be the ones moved, `uv run basedpyright --writebaseline`.

`hobo`, `hobo-cli` and `hobo-eval` need an OpenAI-compatible LLM server at
`[llm] base_url`; the tests do not.

The dashboard's page (`packages/hobo/dashboard/`, its README) is on Node 24
(`fnm exec -- npm ...` where the shell's Node is older): `npm run dev|build|lint|typecheck|test`.
The built page is in git, so Hobo runs without Node: after changing the page, build it
and commit `dashboard_dist/` with the change.

Test files have no `__init__.py`, so their basenames must be unique across packages
(`test_bindle_config.py`). Async tests need no marker.

## Architecture

- **`protocol`**: the messages shared by both sides. Its module docstring is the spec of a
  turn, interruption, holding, turn numbers and speaking unasked: read it before changing
  either side. `protocol.sounds` has the chime and the ring. `protocol.cases` is the
  turns both bindles are run through (see Two bindles).
- **`bindle`**: the client.
  - `client.py`: a state machine (`OFFLINE`, `IDLE`, `LISTENING`, `WAITING`, `SPEAKING`)
    driven by microphone frames and Hobo's messages. It reconnects when the link is lost,
    except after an `error` before `ready` (a wrong token): `run` raises `TurnedAway`.
    `turn_done` counts its own turns, not what Hobo says unasked.
  - `audio.py` (microphone and speaker, real or files: a microphone that stops, or hears
    exact silence, is opened again, and `_list_devices` starts PortAudio anew to find it,
    never while the speaker is open), `camera.py`, `echo.py` (WebRTC echo cancelling, done without once it fails),
    `wakeword.py` (`hey_hobo.onnx` or the microWakeWord `hey_hobo.tflite`).
- **`hobo`**: the server.
  - `server.py`: one WebSocket per bindle, by its `id`; a newer one of the same name takes
    its place, and closes the old `Session` (its turn stopped as at "stop"; the old
    connection is left open, and a command on it refused, saying why: `_replaced`). `build_engine` loads the models and the home once; each
    connection gets a `Session`. `home_assistant` makes every assistant, each bindle's, each
    timer command's and `hobo-eval`'s, so that what is scored is what runs. `Door` lets a
    bindle in by its own token (`[bindles]`) or Hobo's, slowly after a wrong one, and holds
    back only that address (`tokens.py`, as the dashboard's login does), as it does one that
    opens many connections without a hello. What runs for as long as Hobo does (timers,
    `Keeper`, `Home.jobs`) runs `supervised`, started again on failure, a setting broken
    meanwhile (`ConfigError`) too.
  - `pipeline.py`: `Session` runs one bindle's turns: VAD, STT, the LLM, and speech made
    sentence by sentence while the LLM writes, listening for "stop" over it. Its state is
    a `Phase` (idle, listening, answering), the `Turn` that runs (a command, or words
    unasked; whether it has begun, was stopped, was cut by the wake word) and the bindle's
    `Speaker` (how far it has come, as the bindle says or as reckoned). `Engine` holds
    what all bindles share: the models, the bindles connected now (`sessions`), which it
    hands the timers, the camera and the intercom (`reach` on each), and each bindle's
    `Assistant` by its id (`assistant_for`), so a conversation outlives a connection;
    `exclusive` runs each blocking model call in a thread, one at a time per model, and
    logs what fails once nobody waits for it. A turn that fails sends `error`, then
    says `BROKE_OFF` in Hobo's own voice (`_say_broke_off`), after `resume` if held.
  - `heard.py`: the word rules for what was said (`is_stop`, `cuts_in`, `own_voice`,
    `declines`, `asks_to_look`, `asks_to_send`, `asks_for_a_picture`, `awaits_answer`...)
    and what of a reply is left unsaid (`without_offer`), for `pipeline.py` and `llm.py`;
    `timer_words.py` the same for timers, where `read_call` reads a call to `set_timer` into
    what was asked for (`Asked`) before anything is set; `day_words.py` the day said
    ("tomorrow", "friday", "the 3rd") for timers, the calendar and the weather alike, with
    "tomorrow" before `SMALL_HOURS` the day about to begin. `words.py` is what they are all
    made of: `straight`, by which `Assistant.ask` takes a phone's curly quotes for plain
    ones, once for every rule; `squash` and `plain` to compare by, `DAYS`, `WEEKDAY`, and
    the numbers said as words (`NUMBERS`, `NUMBER_WORDS`).
  - `llm.py`: `Assistant` holds the conversation and the system prompt, streams the reply,
    and starts each tool as soon as its arguments are complete; one turn at a time
    (`_asking`), whose `Answer` is the reply and what came of it (`number`, the turn's).
    `ask(text, on_text, asker=, shown=)` sets the context variables for the turn's tools,
    and puts them back after it. Every tool call goes into the conversation with its result
    through `_keep_calls`, a model's round once its tools are done; a shortcut calls its
    tool through `_call`. `Thinking` (one, in `Engine`) notices a model that thinks though
    told not to: the log and the dashboard.
  - `devices.py`: `connect_home` connects Hue, Plejd, Sonos and the iCloud calendar side by
    side, carrying on without any that fail, into a `Home` (tools and a description for the
    prompt). Hue and Sonos may come later or go: `Home.jobs`, run `supervised` by `serve`
    (not by `hobo-cli`), connect the bridge again (`_keep_hue`), look for the speakers
    again (`Sonos.look_again`, also for a room asked for that none known is in, or a
    speaker that did not answer) and read the calendar (`Calendars.run`). A system says
    what is wrong, and that it is right again, through `Home.note`, which replaces its note.
    `Home.follow` offers the light and Sonos tools only while there is something for
    them, and tells `Home.changed` (each `Assistant.offer`, from `build_engine`) only when
    the tools or the description change. A system not set up is not tried (Sonos needs
    none). `hue.py` refuses at once while the bridge is away (`AWAY_AFTER_S`), as Plejd
    does. `fake_home` is the pretend home.
  - `tools/`: one module per integration, each with `tools()` and usually `describe()`.
    `lights.py` is one interface over Hue and Plejd (`PartlyDone` when one system fails).
    `sonos.py` is the speakers, `sonos_music.py` finding what was asked for on Spotify and
    in the favourites (`Finding`), `sonos_queue.py` what is queued on them,
    `sonos_words.py` which room and genre were said. Every speaker is asked through
    `Sonos._ask_each`, and a command for every room starts from `_every_room`, so that one
    that does not answer is looked for, and said. `info.py` is the time, the weather
    (`weather.py`), the news and Wikipedia (`news.py`) and sums (`sums.py`), fetched by
    `web.py` (`http_get`, from public addresses alone). `base.py` has the shared helpers:
    `whole_number` for a number the model may pass as `"40%"`, `cap` for text cut to a
    length, `reason` for what a failure says. `calendars.py` is iCloud's
    calendar over CalDAV, by a client of its own on `requests` (the `caldav` package brings
    urllib3-future, which replaces urllib3 for every package): `day_words.day_said`
    settles the day from the words, and `Calendars.run` keeps the coming week for
    questions and the dashboard, less often while iCloud fails (`RETRY_S`). The client
    follows redirects itself (`ICloud._ask`), never `requests`, and sends the password
    over HTTPS alone. `phone.py` is "send that to my phone", through the Telegram bot
    (`Bot.send`), to `[telegram] user` alone, with the camera's picture when it is meant
    (`Phone._picture`).
  - `timers.py`: timers, alarms, reminders and commands for later (`Timer.kind`), kept in
    `config/timers.json`; `run` rings each in its own task. Added by `build_engine`, not
    `connect_home`. Much of it corrects the model's calls from what was said
    (`timer_words.py`); the cases are in `test_timers.py`. `reach` (from `Engine`) gives
    it the bindles to ring on and the assistants that do a timer's command
    (`_ring_on_bindles`, `_do`), and sum the morning up after its first alarm
    (`_good_morning`, worded by `llm.the_day_asked`, as a plain "what's my day like?" is:
    `asks_about_the_day`), as `bindles.py`'s `Bindle`, which the camera and the
    intercom are given too. A timer keeps the clock time it was set for (`Timer.at`,
    `Timer.clock`): a repeating one goes by it, not by when it last rang, and passes over
    the days it skips (`Timer.skip`, "no alarm tomorrow", from `cancel_timer`).
    `Timers.shown` is what the dashboard shows of them, as `Chat.shown` is of the Telegram
    chat.
  - `vision.py`: the `look` tool: a picture from the bindle (`Session.look`, through the
    bindles `reach` gives it), or from the room's named in what was said
    (`heard.rooms_to_look_in`, `Vision._camera`), or at the picture last sent from the
    phone, for an hour, when what was said points at it (`asks_about_sent`,
    `Vision.keep_sent`), answered by `[vision] model`, which is now the model that talks.
    The last picture is kept in memory, by who asked and in which turn, for the command
    after (`taken`), for `send_to_phone`, which `build_engine` hands it to, and for the
    Telegram chat's reply.
  - `telegram.py`: Hobo's own bot, on `aiohttp`. `Bot` is the few Bot API calls (it keeps
    the token, which is in every address, out of what a failure says); `Chat` takes the
    texts of `[telegram] user` alone by long polling, no port opened, and answers each in
    a conversation of its own (`assistant_for(BINDLE)`, with `asker` set to it), not one
    that came while Hobo was away (`STALE_S`). `connect_home` makes the `Bot`
    (`Home.telegram`, also for `phone.py`) and `serve` runs the `Chat` `supervised`, as
    `Engine.chat`: its turns count for `Engine.idle`, and go into `Engine.turns` for the
    dashboard as a bindle's do (`Chat.record`, `turns.kept_turn`, which both make them
    by), which shows the chat beside the bindles. Text, pictures and voice messages come
    in: a picture sent is `shown` to `look` for that turn, and a voice message is heard by
    the bindles' Whisper and answered in Hobo's voice (`Engine.transcribe`,
    `Engine.synthesize`; `opus.py` reads and makes Telegram's Ogg Opus). A turn that looked
    through a camera sends its picture with the reply.
  - `intercom.py`: the `announce` tool, "tell the kitchen dinner is ready": said on the
    bindles in that room (`Intercom._tell`, which waits up to `TELL_WITHIN_SECONDS` for a
    bindle that went away to come back), and does not wait for it. Like `look`, added by
    `build_engine` over the pretend home's stand-in.
  - `lmstudio.py`: `Keeper` loads the models through LM Studio's API before the warm-up
    (a model loaded just in time gets 4096 tokens and is evicted), and every minute
    after. It reloads one only while `Engine.idle`; other servers are left alone.
  - `dashboard.py`: the page at `[server] dashboard_port`, read only: `/state`, `/events`
    (server-sent events, changes only: made once a tick for all pages by `_produce`, and
    only while one is open; a page that falls behind skips to the latest, and one that
    takes in nothing for `STUCK_S` is let go) and `/conversation/<bindle>` (the Telegram
    chat's too). Timers, Playing and Calendar (`Home.calendar`'s copy, never asked for
    there) show only with something in them. To this machine alone, or with
    `dashboard_host` beyond it over HTTPS, where those need the token, given once at
    `/login` for a cookie of the browser's own (`src/login.tsx`), kept by `logins.py` as
    HMAC(cookie, token) in `config/logins.json` (`hobo-logins` lists and forgets them);
    `/login` takes JSON from its own page alone (`_from_its_own_page`). `away` lists the
    bindles under `[bindles]` not connected, with the last hello as each that `Door`
    turned away (`TurnedAway`: when, from where), not the bindle as turned away: anyone
    may send one. The turns are made into JSON only once another is added (`_turns_text`).
  - `tls.py`: Hobo is its own certificate authority (`config/hobo-ca.pem`, which devices
    trust), and signs a certificate for this machine at each start with
    `hobo-signer.pem`, limited to home names and the networks this machine was on when
    it was made (`_home_networks`; one made before December 2026, every private address).
    The authority's own key is never kept. No extension is marked critical that Mbed
    TLS, on an ESP32 bindle, cannot read.
    `hobo-board-setup` checks Hobo's address by `vouches_for` and by the names the
    certificate is made for (`machine_names`, of `listened_on`); `hobo-certificate` prints
    the authority's fingerprint.
  - `turns.py`: `KeptTurns`, the last turns, also kept in `config/turns.jsonl`; each made
    by `kept_turn`, a bindle's and the Telegram chat's alike.
  - `board.py`: `hobo-board-setup`, which writes an ESP32-S3 bindle's settings (Wi-Fi,
    `id`, `room`, Hobo's address, token, `hobo-ca.pem`, `lights`, and the gains, volume and
    colour order a board is tuned by) and its listening chime (from `protocol.sounds`) into
    its flash over USB, with `--firmware` the firmware too. Its docstring is the layout the
    firmware reads; keep the two in step (`MOST` and the defaults are tested against
    `settings.h`). The token it writes is the board's own (`config.bindle_token`).
  - `firmware.py`: the firmware offered to the boards after that, over Wi-Fi: the build in
    `firmware/build/`, read for the machine it is for, offered once a build to each board
    that says it runs another (`update`, after `ready`), and fetched over HTTPS from the
    bindles' port at a path good for one fetch (`server._firmware_fetched`).
- **`firmware/`**: the bindle on an ESP32-S3 board, in C; its README says what is where.
  `bindle.c` takes the turns as `client.py` does, step for step, in one task; `link.c`
  sends what it says from a task of its own (`sender`), so that it never waits on the
  network. `settings.c` reads what `board.py` writes. `lights.c` draws the ring that
  `bindle.c` decides (`light_up`, from Hobo's `asked` and `failed` in `speak_end`; the
  Python bindle has no lights). `update.c` takes the firmware Hobo offers between turns, on
  trial until Hobo lets it in (`ready`), and goes back to the one before when it does not
  get that far (the bootloader's rollback). `wake_word.cc` runs the Mac bindle's `hey_hobo.tflite`,
  built in from `packages/bindle`, with the Mac's features (`features.c`). `sound.c` is the
  board's microphone and speaker (`sound.h`), drafted from Waveshare's schematic and demo
  and run on no board yet: one I2S port at 16 kHz both ways, what is played resampled to it
  (`resample.c`), and ESP-SR's echo cancelling on the board's loopback. `stand_in.c` stands
  in for both (menuconfig): under QEMU (`qemu.py`) it hears `wake` and `say` typed on the
  console, and on a board it says both once Hobo is ready. ESP-SR brings a second cJSON,
  whose nesting limit `CMakeLists.txt` holds to the bindle's.

## Things that span files

- **Interruption.** After `listening_end` the bindle keeps sending audio, and `Session`
  transcribes it every 300 ms for "stop" (`cuts_in`), the reply's own words in it taken out
  first (`own_voice`, `past_own`, by `Speaker.playing`). "Stop the music" is a whole command
  (`TAKES_AN_OBJECT`); what follows another lead-in is carried on only when said apart ("no,
  the kitchen", not "no problem"). A cut-off turn stops its tools and keeps their calls in
  the conversation (`_keep_started`, `_cut_short`, through `_keep_calls`): a call left
  without a result makes the model server refuse every later request.
- **Holding** (`pause_on_speech`): `_hold` pauses a reply on "no", "wait" or "hobo"
  (`may_cut_in`), or on a "stop" that may go on ("stop the music", `may_take_an_object`),
  then sends `stop` or `resume`, or lets go of a hold the bindle stopped keeping
  (`_watch_hold`). A command heard whole over a held reply is answered at the next `wake`
  (`_carry`). Every way a turn ends lets go of a hold on both sides, a check of what was
  said over it that breaks too (`_on_overheard`).
- **Two bindles.** The Python bindle and `firmware/` are two clients of one protocol. A
  change to the protocol, or to what a bindle does (not how the Mac does it), goes into
  both: into the firmware where it already does that part, and into the roadmap's ESP32 item
  where it does not yet. A new field in a message is optional, so a board keeps working
  until it is flashed again. What Hobo can decide, Hobo decides, so that there is less to
  port. `protocol.cases` are turns both are put through, the messages Hobo sends and the
  states, lights and messages that follow (`test_bindle_cases.py`, and `test_firmware.py`
  under QEMU): a change to what a bindle does goes there first. A board's lights (`light_up`
  in `bindle.c`) and the dashboard's ring of each bindle (`Session._light`) are worked out
  alike: a change to one goes into the other (`test_dashboard.py` holds the names to
  `lights.c`).
- **Not the model's to decide.** Code handles what the model got wrong time after time: a
  bare "no" to a question (`declines`), leaving rude mode (`LEAVES_RUDE`), a plain "what do
  you see" (`asks_to_look`), a plain "send that to my phone" (`asks_to_send`), "take a
  picture and send it to me" (`asks_for_a_picture`, `_look_and_send`), something to do said
  with an alarm by "and" alone, which is for now (`done_now`), and what is tied to its
  ringing, which is not done now as well (`done_as_it_rings`, of an alarm being set alone), genres
  (`genre_asked`), which room the music is in (`Sonos._speaker`), which room's camera to look through
  (`rooms_to_look_in`), a picture sent from the phone, pointed at (`asks_about_sent`), the
  rooms music moves from (`sonos_move_music`: the one the user named, or all), and a command
  said again, whose earlier exchange is left out of the conversation so the model does not
  answer from it (`_forget_asked_before`), and all timers cancelled only when the user said
  so, and of the kind they said (`all_said`: "all my alarms" came as "all"): "no alarm
  tomorrow" came as "all" (`ALL_SAID`), and is a day skipped (`one_time_said`);
  an alarm renamed or given something to do, which the model cancels and sets anew, is the
  same alarm, on its days (`Timers._cancelled`, `name_said`), and one renamed
  (`change_timer`) is given a name the user said. Which one is meant, in any room, is
  `Timers._one`'s, by the room it was set in too (`_which`, `rooms_named`), and it stays that
  room's: only what the user said of it is changed (`new_time`, `new_days`, `new_command`).
  A time of day goes to the voice in words, by `[timers] clock` (`tts.spoken`): the model
  wrote "9:00 AM" on the 24-hour clock, and the voice reads figures one by one.
- **Context variables** in `tools/base.py`: `utterance` (what the user actually said, for
  tools that must not trust the model's paraphrase; an answer comes with the command whose
  question it answers, but not after an offer of more, `awaits_answer`), `asker` (which
  bindle), `here` (its room), `say`, `answered` (the reply before, for "send that"),
  `called` (the turn's tools so far, so that "look it up and send it" is not sent the reply
  before), `turn_number` (to tell the turn before from earlier ones: `Info.read_last`) and
  `shown` (a picture sent from the Telegram chat, which `look` looks at in place of a
  camera's). `Assistant.ask` alone sets them, for its turn, and puts them back after.
- **Speaking unasked.** `Session.announce` (timers, through `Timers._ring_on_bindles`, and
  messages from another room, through `Intercom._tell`) waits until the bindle is free and its
  speaker quiet (`Speaker.wait`), and after a reply that listens on, for the bindle's
  `wake` (`LISTEN_ON_SECONDS`). A bindle that says `played` in its hello says how far its
  speaker has come, and that it has played out (`on_played`): Hobo goes by that, and
  reckons from what it sent only for older boards. It runs as the turn, so "stop" and the
  wake word cut it off, and sends at most `AHEAD_SECONDS` ahead. The wake word counts it as
  heard only once it was being played (`Turn.begun`, and `Speaker.started` where the bindle
  says); else it is said again, as it is when the bindle never says it played it
  (`SAID_AGAIN_AT_MOST`). `wanted` is asked again as it is said (`STILL_WANTED_EVERY_S`):
  what is no longer to be said, an alarm cancelled as it rings, is stopped with `stop`
  (`_hush`). A reply is sent at most `REPLY_AHEAD_SECONDS` (20 s) ahead, so that a long
  one fits a board's queue (`audio.c`, 87 s); the turn's time on the dashboard leaves out
  that wait.
- **Tools.** A handler is async and returns a string for the LLM. It raises `ToolError` for
  a failure the LLM should explain (`final=True` stops further calls). A tool with
  `speaks=True` (`look`) speaks its own reply; one with `acts=True` changes something now
  (the lights, the music, a message). `match_name` resolves spoken names, with
  `rooms=True` for rooms, which a number tells apart.
- **Timers** set by length are due at a timestamp, and `run` looks at the clock every
  `LOOK_EVERY_S`: asyncio's waits stand still while a Mac sleeps. Nothing can be set for
  later while a timer's command runs (`doing`), or it could set itself again for ever.
- **The bindle's room.** `room` in `hello`, or Hobo's `[rooms]` by the bindle's id over it
  (`bindle_rooms`, read at each connection: a board moved needs no flashing), becomes
  `Assistant.room`, `here`, and a prompt line for lights and scenes (`IN_ROOM`). The room
  for music is worked out by `Sonos._speaker`, not the model. The cases are `IN_A_ROOM` in
  `evaluate.py`.
- **Adding a tool or changing the prompt** costs speed and accuracy. Add a stand-in to
  `fakes.py` and cases to `CASES` in `evaluate.py`, and run `hobo-eval`. The score moves
  by a command from run to run; the roadmap lists rewordings that broke other cases.
- **Context.** `_forget_old` drops the oldest half of a conversation when it is long or
  past `FULL` of the context (`cfg.llm.context`, shared by all assistants, which `Keeper`
  sets to what LM Studio has loaded and changes when that does).
- **Prompt order.** `Assistant.system` puts what rarely changes first, for the model
  server's prompt cache; the time is a tool, not a prompt line. The home's description
  changes only when a system comes or goes, or its rooms do (`Home.follow`), and then each
  connected bindle's prompt is read into the cache anew while none is spoken to
  (`Engine.warm_anew`).
- **Rude mode** words the reply and nothing else: the command runs as normal, a groan
  (`GROANS`) is said at once, and `_reword` rewords the reply in a request of its own. The
  conversation keeps the reply as first given (`Answer.kept`), which is said when the
  rewording fails, and starts afresh from the turn that ends rude mode. Insults in the
  system prompt cost commands: the roadmap has the numbers.
- **The dashboard's page** keeps the rules in its README (read it before changing the
  page): `src/lib/state.ts` mirrors `Dashboard.state` (`test_dashboard.py` compares the
  two), shadcn's `src/components/ui/` is never edited by hand, what is shown goes in as
  text, never HTML, and the palette.
- **Tests use stand-ins, not mocks.** `hobo/fakes.py` is the pretend home (also for
  `--dry-run` and `hobo-eval`), with a log of actions to assert on. `hobo/tests/hobo_rig.py`
  has what Hobo's tests share: a stand-in model server that refuses a call left without its
  result (`ModelServer`), `engine`, `until`, `FakeAssistant`. A test that a line is not
  logged names it in `test_absent_log_lines.py`, which checks it is still in the code.
  `test_firmware_constants.py` reads what the firmware and the Python side share from its C.
  `bindle/tests/bindle_rig.py` stands in for audio, the wake word and Hobo;
  `test_bindle_with_hobo.py` runs the real bindle against the real server in memory, and
  `firmware/tests/test_firmware.py` the firmware under QEMU against it over TLS.
- **One model, on the Mac.** master runs Qwen3.5 35B A3B (MLX) on the Mac.
  `feature/hobo-pc-qwen-8b` (for a 16 GB card) is kept as it was on 19 December 2026:
  changes no longer go to it, though the code stays cross-platform. Two tool descriptions
  there are worded for `qwen3-8b`, each with a comment on master.

## Configuration and files

- `config/config.toml` is in git. `secrets.toml` (with `[bindles]`, each bindle's own token,
  `[icloud]`'s Apple ID and app-specific password, and `[telegram]`'s bot token and user),
  `sonos_tokens.json`, `plejd_site.json`, `memory.json`, `timers.json`, `turns.jsonl`,
  `logins.json`, `hobo-ca.pem`, `hobo-signer.pem`, `models/` and `rec/` are not.
  `HOBO_CONFIG_DIR` moves the folder, which is `config/` in the current directory: run
  commands from the repo root.
- `load_config` refuses a key that is not a field of its section's dataclass, or a value of
  another type: a new setting is a field there, with its type. One that is a key, a password
  or leads to someone is a `secret()` field, which `config.toml` may not hold (the bindle's
  loader checks its keys and types the same way, through `protocol.settings`, and refuses
  its tokens there too). A setup saves its answers in one write (`save_secrets`), once all
  are given. `[bindles]` is checked by `config._own_tokens`, at start and as it is read
  again while Hobo runs. A setting taken away goes in `config.GONE`, with what took its
  place: warned of and passed over, so that Hobo still starts after the update.
- `tools/train_wake_word.py` and `tools/train_micro_wake_word.py` are standalone uv
  scripts that download about 28 GB and run for hours: do not run them casually.
- Hobo refuses to listen beyond localhost without `[server] token`, and refuses WebSocket
  connections that send an `Origin` header. Beyond localhost it serves TLS only (`wss://`,
  `https://`), and a bindle refuses a `ws://` address of another machine.

## Style

- PEP 8, with lines up to 100 characters.
- The dashboard is TypeScript at the newest ECMAScript edition TypeScript supports
  (`target` and `lib` in the tsconfigs, ES2025 now): use modern built-ins freely, as it
  only runs in a current browser on Hobo's machine. Raise them when TypeScript adds the
  next edition.
- The firmware is C on ESP-IDF, in ESP-IDF's style: 4 spaces, braces on the same line
  and always, lines up to 100 characters as in Python. C++ only where a library is
  (`wake_word.cc`), behind a C header. A module's public functions take
  its file's name (`link_start`, `settings_load`), its file-level variables `s_`, and each
  file logs with `ESP_LOGx` and a `TAG` of its own, never `printf`.
- `ESP_ERROR_CHECK` stops and restarts the board: only at startup, for what it cannot run
  without. What fails later (Wi-Fi, Hobo, a message) is logged and tried again. What a
  person must put right says what to do, as `hobo-board-setup` does.
- Memory is set at startup: static buffers, or one allocation, never one per frame or
  message. A task's stack is sized by hand; one that does TLS needs 8 KB. The main
  task's is checked by `#error` in `main.c`. `link.c`'s waits and the WebSocket client's
  (`CONFIG_ESP_WS_CLIENT_TX_LOCK_TIMEOUT_MS`, `network_timeout_ms`) are set against each
  other, and checked: change them together.
- Build settings go in `sdkconfig.defaults` (`sdkconfig.qemu` for QEMU alone), never in
  the generated `sdkconfig`. ESP-IDF keeps what a generated `sdkconfig` says over a default
  changed since, so a setting the code cannot do without is checked with `#error`, which
  says to delete it (`qemu.py` remakes its own). The build has no warnings: `main/` treats
  them as errors.
- Comments and docstrings say why, in plain words, and the code relies on them: keep them
  true when behaviour changes. That is where the detail goes.
- After a feature or fix, update `README.md` (what a user can say or set), `roadmap.md`
  (done, tried and dropped, the open item moved to Done), and this file when the
  architecture or a rule that spans files changes: a line or two each, said in one doc
  and linked from the others. The detail goes in the code's comments.
- Conventional Commits with the package as scope (`feat(bindle): ...`).
