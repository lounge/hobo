# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Hobo is a local voice assistant. A **bindle** (microphone, wake word, speaker) streams audio over a WebSocket to **Hobo** (speech-to-text, LLM, home control, text-to-speech). `README.md` describes usage and `roadmap.md` lists what is done and what is open.

## Commands

A uv workspace on Python 3.12; one virtual environment at the root.

```sh
uv sync
uv run pytest                                             # all tests, about 20 s, no hardware or network
uv run pytest packages/hobo/tests/test_pipeline.py        # one file
uv run pytest packages/hobo/tests/test_llm.py -k rude_mode  # tests whose name contains this
uv run ruff check                                         # line length 100

uv run hobo --dry-run            # the server with a pretend home; needs the LLM server and speech models
uv run bindle                    # the microphone client; start Hobo first
uv run bindle --wav-in command.wav --wav-out reply.wav   # one turn without a microphone
uv run hobo-cli --dry-run -v "turn off the kitchen lights"   # text straight to the LLM and tools
uv run hobo-eval --model A --model B                     # score models on sample commands
uv run hobo-eval --rude                                  # the same with rude mode on
```

The dashboard's page is the one part not in Python: React, Tailwind and shadcn/ui in `packages/hobo/dashboard/`, on Node 24 (`.node-version`; `fnm exec -- npm ...` where the shell's Node is older).

```sh
cd packages/hobo/dashboard
npm install
npm run dev      # the page with live reload, over a running Hobo's /state
npm run build    # into packages/hobo/src/hobo/dashboard_dist/
npm run lint
```

The built page is in git, so that Hobo runs without Node: after a change to the page, build it and commit `dashboard_dist/` with the change.

`hobo`, `hobo-cli` and `hobo-eval` need an OpenAI-compatible LLM server (LM Studio or Ollama) at `[llm] base_url` in `config/config.toml`. The tests do not.

Test files have no `__init__.py`, so their basenames must be unique across packages (hence `test_bindle_config.py`). Async tests need no marker (`asyncio_mode = "auto"`).

## Architecture

Three packages under `packages/`:

- `protocol`: the message types shared by both sides. Its module docstring is the specification of a turn, of interruption and of turn numbers. Read it before changing either side.
- `bindle`: the client. `client.py` is a state machine (`OFFLINE` until Hobo has taken it, then `IDLE`, `LISTENING`, `WAITING`, `SPEAKING`) driven by microphone frames and by Hobo's messages. `audio.py` holds the real and the file-based microphone and speaker (which can be paused and played on), `camera.py` the camera, which takes one picture when Hobo asks (`look`), `echo.py` the WebRTC echo canceller, `wakeword.py` openWakeWord with the bundled `hey_hobo.onnx`, or microWakeWord with `hey_hobo.tflite` (`wake_word = "hey_hobo.tflite"`): the same phrase as a microcontroller would run it, kept to compare the two.
- `hobo`: the server, in layers:
  - `server.py`: one WebSocket per bindle. `build_engine` loads the models and the home once; each connection gets a `Session`.
  - `pipeline.py`: `Session` runs one bindle's turns: endpointing (VAD), transcription, the LLM, and speech synthesized sentence by sentence while the LLM is still writing. It also listens for "stop" over a reply. `Engine` holds what all bindles share; `exclusive` runs each blocking model call in a thread, one at a time per model.
  - `clips.py`: replies spoken by the Sonos speaker in the bindle's room in place of the bindle (`[bindle] speak_in_room`, with `room`). `ClipServer` serves a reply over HTTP while it is being made, `SonosVoice` tells the speaker to fetch and play it as an audio clip over the music. `Session` then sends no audio, and `speak_end` only when the room has heard the reply.
  - `timers.py`: `Timers` keeps the timers, alarms and reminders of all bindles, in `config/timers.json`, and its `run` rings each when it is due. One set with a `command` ("turn off the lights in ten minutes") is not said: `Engine._do` gives the command to an assistant of its own then, and nothing can be set for later meanwhile (`doing`), or a timer could set itself again for ever. A command the model made up, with no word of what the user said in it, or one that is the timer itself (`_ITSELF`: "wake me up"), is dropped when the timer is set, and the model is told so (`NOTHING_TO_DO`), or its reply would promise what will not be done. Its tools are added by `build_engine`, not by `connect_home`: only Hobo stays up long enough to ring one.
  - `vision.py`: `Vision` is the `look` tool. It gets a picture through `Engine._see` and `Session.look`, which asks the bindle that was spoken to and waits for its `image`, and has a second model (`[vision] model`) answer a question about it. The model that talks only sees that answer, as text. Added by `build_engine`, like the timers.
  - `dashboard.py`: `Dashboard` serves a web page (built from `packages/hobo/dashboard/`, see below) at `[server] dashboard_port`, to this machine only, and what it shows, whole at `/state` and at `/events` as a stream (server-sent events) the page keeps open: everything once, then every `EVENTS_EVERY_S` each part that is no longer what was sent and the lines the log has gained (each has a number, `n`). Every message carries Hobo's time, which the page counts timers down by. `close` cancels the streams, or the server would wait for them. One thing is asked for apart, when someone opens it: `/conversation/<bindle>`, the prompt and the messages the model holds for that bindle (`Assistant.transcript`). It shows: each `Session.status()`, with its `Assistant.status()` (how full the conversation is, and rude mode) as `talk`, the last turns with their timings and each tool call's arguments, result (its first `KEPT_RESULT` characters) and running time, `ToolCall.took` (`Engine.turns`, which `Session._respond_inner` adds to), the timers, the home and the end of the log. The home is `rooms()`: each room's lights as their systems last told (`Home.lights`, read without asking anything) with the speaker of the same name (`Home.music`). A speaker has to be asked, which blocks: `_ask_speakers` has `Sonos.playing` run in a thread when what it holds is `MUSIC_EVERY_S` old, started by a page's asking and never waited for, so `/state` answers with what was last heard. It only shows: nothing can be said or changed through it, and it refuses a request under any name but this machine's (`_local`). The page's files are served from `dashboard_dist/` under a content policy that lets it fetch from nowhere but Hobo (`POLICY`), and `_asset` gives out files of `assets` alone: a name can arrive with `%2f` in it.
  - `turns.py`: `KeptTurns` is the `Engine.turns` of a real home with a dashboard: the last turns, each also written to `config/turns.jsonl` as it is added, and read back at the start. `build_engine` puts it in; an `Engine` made any other way (a test, `--dry-run`) keeps its turns in memory.
  - `llm.py`: `Assistant` holds the conversation and the system prompt, streams the reply and starts each tool the moment its arguments are complete. Works with any OpenAI-compatible server.
  - `devices.py`: `connect_home` connects Hue, Plejd and Sonos side by side, carries on without any that fail, and returns a `Home`: the tools plus a description of rooms and devices that goes into the system prompt. `fake_home` builds the pretend home.
  - `tools/`: one module per integration. Each exposes `tools()` (a list of `Tool` from `tools/base.py`) and usually `describe()`. `lights.py` is the one light interface over Hue and Plejd (`LightClient`, `Combined`).

### Things that span files

- **Interruption.** The bindle keeps sending audio after `listening_end`. `Session` transcribes it every 300 ms for "stop" (`cuts_in`, `is_stop`), cancels the turn's task and sends `stop`. `Assistant._cut_short` then repairs the history, because a tool call left without its result makes the model server refuse every later request. Each `wake` carries a turn number that Hobo echoes; the bindle drops messages from an earlier turn. With `pause_on_speech`, `Session._hold` sends `pause` when what has been overheard so far begins with a word that may interrupt (`may_cut_in`: "no", "wait", the name "hobo"), and when the person has finished either `stop`, or `resume` if it was not for Hobo. It does not hold at the first sound of a voice: music in the room then held every reply. Whoever a reply is held for is given longer to finish (`HELD_END_SILENCE_MS`, where a command has `end_silence_ms`): a pause after "no, wait" ended it there, and the words before the pause were answered alone. A whole command heard over a held reply is kept (`_carry`) and answered at the bindle's next `wake` without being listened for again. A hold can begin while Hobo is still working, before the reply: the bindle then sends audio over the held reply even without echo cancelling, and a reply that turns out to be spoken by a Sonos room is let go again (`_in_a_room`), or nothing would ever end the hold.
- **Questions.** A reply that ends in a question (`ASKS` in `llm.py`) is listened on after without the wake word (`_asked`, `_answering`). A bare "no" to it (`declines`: "no, thank you", "nothing else") is not the model's to answer: `Session` goes quiet and `Assistant.declined` puts the "no" and an "Okay." in the conversation, so the question is not left open for the next command to be taken as its answer. The model answered "no" to its own "Would you like help with something else?" with the same question, time after time. "No, the kitchen" is an answer and goes to the model.
- **Speaking unasked.** `Session.announce` is how Hobo says something no command asked for; a timer that runs out reaches it through `Engine._ring`. It waits until no command is being heard or answered and, by Hobo's own count of the audio it sent (`_quiet_at`), the bindle's speaker is quiet, then runs as the turn so that "stop" and the wake word cut it off like a reply. Its messages carry no turn number. The bindle needed no change for it, and the protocol's docstring says what a bindle must do.
- **Tools.** A handler is an async function that returns a string for the LLM. It raises `ToolError` for a failure the LLM should explain; `final=True` also stops further tool calls that turn. A tool with `speaks=True` (`look`) gives the reply itself when it is the one thing asked for: what it passes to `say` is spoken while it is being made, and the LLM is not asked to reword it. A plain request to look (`asks_to_look` in `llm.py`: "what do you see", "what are you seeing") is not the model's to decide: `Assistant.ask` calls `look` itself (`_call`) and puts the call in the conversation as the model would have. After a few stock answers the model took the question for small talk and said it had no camera. Anything else about what is in front of it, or a look asked for with something else, is still the model's. `match_name` in `tools/base.py` resolves spoken names to devices. A genre ("play some jazz") is not the model's to recognize either: `_genre` in `tools/sonos.py` knows the common ones (`GENRES`) whatever `kind` the model sends, and `_pick_playlist` then takes a playlist of Spotify's own before anyone else's. The `utterance` context variable holds what the user actually said, for tools that must not rely on the LLM's paraphrase, and `asker` which bindle they said it to.
- **The bindle's room.** A bindle says which room it is in (`[bindle] room`, `room` in `hello`), and what is asked for with no room named is meant for there. `Session` gives it to its `Assistant` (`room`), which sets the `here` context variable for the tools and adds a last line to the system prompt (`IN_ROOM`) about lights and scenes: those are the model's to name. Music is not: the model is to leave the room out, and `Sonos._speaker` works out which is meant: music is started in the user's room, and "pause", "next" and the volume are for the music there if it is on, else wherever it is. The user's room given by the model without having been said is dropped (`_named`), or "pause the music" would pause a silent room. A scene that several rooms have is the user's room's (`activate_scene`). A timer's command is done for the room of the bindle it was set from, if that is still connected (`Engine._do`). `IN_A_ROOM` in `evaluate.py` holds the cases.
- **Adding a tool** costs the LLM speed and accuracy. Add a stand-in to `fakes.py` and cases to `CASES` in `evaluate.py`, and run `uv run hobo-eval`. Prompt changes in `llm.py` (`SYSTEM`, and `RUDE` with `--rude`) are judged the same way: the roadmap records rewordings that fixed one case and broke others. The score moves by a command from run to run.
- **Context.** `Assistant._forget_old` drops the oldest half of a conversation when it is long (`max_messages`) or, by the model server's count of tokens in the last turn (`_used`), takes more than `FULL` of the model's context (`[llm] context`, which `_warm_up` in `server.py` asks LM Studio for). `ask` starts afresh and tries once more if the server refuses a prompt as too long all the same.
- **Prompt order.** `Assistant.system` puts what rarely changes first so the model server's prompt cache survives. The time is a tool and not a prompt line for the same reason; a bare greeting gets the part of the day added to the user's message (`with_the_hour`).
- **Rude mode.** It words the reply and nothing else. `Assistant._answer` handles the command as ever but keeps the reply unheard; the moment one begins it says a groan picked from `GROANS`, and `_reword` then asks the model, in a request of its own (`RUDE`, `RUDE_EXAMPLES`, a name from `NAMES`), to word the reply rudely. That is what is said and what `Turn.reply` holds; the conversation keeps the reply as it was first given (`Turn.kept`), so tools are chosen as in normal mode. Insults in the system prompt cost commands: the roadmap has the numbers. `spoken` in `tts.py` takes a written `*sigh*` and stray asterisks out of what the voice is given. The model switches it on (`set_mode`), but the way out is not left to it: while it is on, `Assistant.ask` itself takes "normal mode", "stop being rude" or any mode asked to end (`LEAVES_RUDE`) and answers without the model. "Rude mode" is heard as "Brood Mode", and nothing in the conversation tells the model which mode it is in, so it said it was in normal mode already.
- **The dashboard's page.** `src/lib/state.ts` holds the shape of what is shown and listens to `/events` (`useHobo`), putting each part that arrives in place of the one it had; a field added to `Dashboard.state` is added there too. `src/panels/` has one file for each part of the page, and `src/components/ui/` are shadcn's components, added with `npx shadcn@latest add <name>` and not edited by hand. What is shown was said in a room or written by a model, so it goes in as text and never as HTML, which `test_dashboard.py` checks in the page's source. The parts of a turn's time have two colours of their own (`--series-1`, `--series-2` in `index.css`, a pair checked for those who see colours differently) in the turns' bars and in the chart (`panels/speed.tsx`, on shadcn's chart, which is Recharts); the green, blue and amber are for what a bindle is doing. Fonts and icons come from npm packages and are built in: the content policy stops anything fetched from elsewhere.
- **Tests use stand-ins, not mocks of libraries.** `hobo/fakes.py` is the pretend home, also used by `--dry-run` and `hobo-eval`; it records actions in a log that tests and eval cases assert on. `bindle/tests/bindle_rig.py` stands in for audio, the wake word and Hobo. `test_bindle_with_hobo.py` runs the real bindle against the real `server.handle` and `Session` over an in-memory connection.

## Configuration and files

- `config/config.toml` is in git. `config/secrets.toml`, `sonos_tokens.json`, `plejd_site.json`, `memory.json`, `timers.json` and `turns.jsonl` are not; the setup commands write them. `HOBO_CONFIG_DIR` moves the folder, which otherwise is `config/` under the current directory, so run commands from the repository root.
- `models/` (voice model, wake word training data) and `rec/` are not in git.
- `tools/train_wake_word.py` is a standalone uv script with its own dependencies, not part of the workspace. It downloads about 28 GB and runs for an hour or two; do not run it casually. `tools/train_micro_wake_word.py` beside it trains the microWakeWord model on the same clips (it imports the first script for them) and its `test` prints the two models side by side.
- Hobo refuses to listen beyond localhost without `[server] token`, and refuses WebSocket connections that send an `Origin` header (a browser).

## Style

Python code follows [PEP 8](https://peps.python.org/pep-0008/), except that lines may be up to 100 characters (`[tool.ruff]` in `pyproject.toml`).

Comments and docstrings say why, in plain words, and the code relies on them: keep that up when changing behaviour.

After every feature added or bug fixed, read `README.md`, `roadmap.md` and this file and bring them up to date with the change before calling it done: what a user can say or set goes in the README, what was done (and what was tried and dropped) on the roadmap, with the open item it settles moved to Done, and how the code now works here.

Commit messages follow Conventional Commits with the package as scope (`feat(bindle): ...`).
