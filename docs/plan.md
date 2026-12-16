# Hobo: satellite + brain

## Context

A private, fully local voice assistant. A **satellite** (Mac now, Raspberry Pi later) hears a wake word, streams speech to a **brain** (PC with RTX 4080 16 GB, 64 GB RAM), which transcribes it, decides what to do, acts on the home, and streams a spoken reply back. First proof of concept: control Hue lights and Sonos by voice, in English; Plejd lights were added along the way. Later: a door camera that recognizes you coming home and greets you.

Main goal besides function: it must feel fast. Target is under ~1.5 s from end of speech to the start of the spoken reply, with the light or speaker reacting before the reply is spoken.

## Decisions

- **Language: Python 3.12 for both parts, managed with `uv`.** Latency here is dominated by model inference and by streaming design, not by the host language, and every library needed (speech models, `aiohue`, `soco`) is Python-first. The satellite talks to the brain over a small language-neutral protocol, so it can be rewritten in Rust or Go for the Pi later if Python turns out too heavy there. Not doing that up front.
- **Brain location is just a URL.** The Mac (M5 Max, 128 GB) can run the whole brain itself, so phases 1-2 are developed on one machine and the brain moves to the PC in phase 3 with a config change.
- **Transport: one WebSocket per satellite**, JSON control messages plus binary audio frames (16 kHz mono 16-bit PCM up, 24 kHz PCM down). Message types include a generic `event` and `image` from day one so the camera fits later without a protocol change. Shared-secret token, LAN only.
- **Thin satellite.** It does only: microphone capture, wake word, streaming, playback. All heavy models live on the brain, which keeps the Pi version cheap.
- **Only a satellite may connect.** The brain refuses a connection that carries a browser's `Origin` header: without that, a web page open on the brain's machine could give commands and hear the replies, with no token needed on 127.0.0.1.
- **Neither side waits for ever.** The satellite gives up on a turn when the brain has been silent for 30 seconds, also in the middle of a reply; a speaker that fails loses that reply, not the satellite; the brain gives up on the LLM after `timeout_s`.

## Pipeline

| Stage | Where | Choice | Budget |
|---|---|---|---|
| Wake word | satellite | openWakeWord (ONNX, runs on a Pi) | always on |
| End-of-speech detection | brain | Silero VAD, ~400 ms of silence | 400 ms |
| Speech to text | brain | faster-whisper (`distil-large-v3` / `large-v3-turbo`, CUDA on the PC, Metal (`mps`) on the Mac) | ~150 ms |
| Intent + reply | brain | Local LLM with tool calling behind an OpenAI-compatible API (LM Studio or Ollama), ~8B-class model kept loaded | ~300 ms to tool call |
| Home control | brain | `aiohue` (Hue local API v2), `pyplejd` (Plejd over Bluetooth), `soco` (Sonos, and Spotify through it) | ~100-350 ms |
| Text to speech | brain | Kokoro, synthesized and streamed sentence by sentence | ~150 ms to first audio |

The exact LLM is picked by measurement in phase 1 (a few candidates, scored on tool-call accuracy over ~50 sample commands and on time to first tool call). STT, LLM and TTS each sit behind a small interface so a model can be swapped without touching the pipeline.

Speed rules built in from the start:
- Everything streams; nothing waits for a full result when a partial one is usable.
- The tool call executes as soon as it is parsed, before the reply is generated or spoken.
- Models stay loaded in VRAM; the system prompt (with the room and device list) is kept short and stable so it stays cached.
- Every turn logs a timing line (speech to text, first tool call, first audio, total, counted from the end of speech), so tuning is based on numbers.

## Hue connection

The bridge is a BSB002 (square, second generation) at `192.168.0.6`, which supports the current local API (v2). Everything stays on the LAN; no Philips cloud account is involved.

1. **Pair once.** A `brain-hue-pair` command asks you to press the round button on the bridge, then, retrying for up to 60 s, sends `POST https://192.168.0.6/api` with `{"devicetype": "hobo#brain", "generateclientkey": true}`. The bridge returns an app key, which is stored in `config/` (git-ignored). It does not expire.
2. **Talk to it.** All calls go to `https://192.168.0.6/clip/v2/resource/...` with the header `hue-application-key: <key>`: `light`, `grouped_light` (a whole room or zone in one call), `room`, `zone`, `scene`. The `aiohue` library wraps this.
3. **Stay in sync.** The bridge pushes state changes over a server-sent event stream (`/eventstream/clip/v2`), so the brain always knows current light state without polling, including changes made from the Hue app or wall switches.
4. **Find it.** The bridge uses DHCP. The brain connects to the configured address (`192.168.0.6`); only if that fails does it look the bridge up by mDNS (`_hue._tcp`) using the stored bridge ID (`0000000000000000`). A DHCP reservation in the router is still worth setting.
5. **TLS.** The bridge serves a certificate signed by Signify's private root, not a public one. `aiohue` connects without verifying it, and nothing checks the bridge ID against it, so the connection is encrypted but the bridge is not authenticated. Accepted on the home LAN; pinning the certificate is possible later.

At startup the brain reads rooms, zones, lights and scenes from the bridge and puts their names into the LLM prompt, so "living room" or a scene name resolves to the right resource.

## Plejd connection

Plejd has no local API: its lights talk over an encrypted Bluetooth mesh, and the mesh key lives in the Plejd account.

1. **Fetch the key once.** `brain-plejd-login` asks for the account's email and password, downloads the site (mesh key, devices, rooms) to `config/plejd_site.json` (git-ignored) and forgets the password. Run it again after adding or renaming devices.
2. **Control over Bluetooth.** The brain connects to the Plejd device with the strongest signal, which relays to the others, so its machine must be in Bluetooth range of one of them. No cloud after the login.
3. **Confirm every change.** A write that does not get through is not reported, so after each command the lights are asked for their state, and the reply says so if they did not change.
4. **Combine with Hue.** Both systems sit behind the same light tools. A room or light with the same name in both acts as one, and "all" reaches both.

## Sonos and Spotify

Music is started through Sonos itself (`soco`), using the Spotify account linked to the Sonos system (`brain-spotify-link`), as the Sonos app does. Two findings shaped it:

- Queueing a long playlist takes a speaker tens of seconds, so one track is queued and started first and the next 50 are added in the background.
- The queue is never cleared before new music. A speaker whose queue was just cleared plays its previous song under the new title. New music is queued after the old, jumped to, and the old tracks are removed afterwards.

- A later command wins over music still being queued: "stop" during a long playlist's loading means it does not start, and other music asked for meanwhile is answered within a few seconds and starts when the speaker is free.
- "All rooms", "every room" and "everywhere" are taken from what was said, not from the model's call: named in the tool's description, "all" was also sent for a plain "turn it up". A room asked for "only" leaves the rooms it plays with first.

## Conversation

- **Follow-up questions.** When a reply ends in a question, the brain marks `speak_end` with `listen`. The satellite plays the reply out, waits a moment for its echo to die, and sends `wake` with `follow_up` and audio again, so the answer needs no wake word. No answer within the usual few seconds ends the turn.
- **Keep listening.** With `keep_listening` set, every reply is followed by listening in the same way, so commands can follow each other without the wake word. A few seconds of quiet, or a lone "okay" or "thanks", ends it and the wake word is needed again. So does reaching `keep_listening_limit` commands in a row (8 by default, 0 for no limit), so that a TV or the music it just started cannot keep it answering; a reply that asks a question is still listened to.
- **An answer is read with its question.** The tools see what the person said, not only the model's call, and for an answer such as "Bedroom." that includes the request it completes: without it, a playlist asked for a moment earlier was taken for a plain "play music".
- **Emoji are removed from replies**, before they are spoken and before they are kept: one left in the conversation invites more.
- **Memory of the conversation.** The last 40 messages are kept; when that is reached the oldest half is dropped, at a user message. Three minutes without a word starts a fresh conversation.
- **Long-term memory.** "Remember that ..." saves a note to `config/memory.json`. The notes are part of every prompt, so there can be at most 50.
- **Time and rude mode are tools.** A clock in the prompt changed how the model read some commands (it sent "play sleep token" to the bedroom), so the model asks for the time only when it needs it.

## Information

Weather, news, Wikipedia and sums are tools like the lights are. Three of them are where the assistant stops being fully local: what is asked leaves the home, without any account or key.

- **Weather** comes from Open-Meteo, which is sent the home's coordinates (set under `[weather]`) or the name of the place asked about.
- **News** is read from the RSS or Atom feeds under `[news]`, a few headlines from each in turn. They are fetched again after ten minutes, so "the second one" still means the same headline a moment later.
- **Wikipedia** is sent the question. Its search often ranks the right page second for a question in plain words, so the three closest pages are handed to the model.
- **"Tell me more"** fetches the article behind a headline, or the whole Wikipedia page, and the model summarises it. A news page that gives no readable text falls back to the feed's own summary.
- **Sums** are worked out on the brain: only arithmetic is accepted, nothing is run as code, and numbers are kept small enough that no sum can take long.

What is fetched is treated as hostile: a fetch has ten seconds and five megabytes, and a link or redirect to an address inside the home network is refused. A news feed kept on the home network would be refused too.

Results are written the way they should be said ("minus 3 degrees", "2 millimetres"), and a service that cannot be reached ends the turn with that explanation, so the model does not answer from memory instead.

## Layout

```
pyproject.toml              uv workspace
config/                     config.toml (settings); secrets and keys, git-ignored
packages/
  protocol/src/protocol/    message types shared by both sides
  brain/src/brain/
    server.py               WebSocket server, one session per satellite
    pipeline.py             VAD -> STT -> LLM -> tools -> TTS, with timings
    vad.py  stt.py  tts.py  speech models; models.py downloads the voice
    llm.py                  the tool-calling loop, the conversation, time and rude mode
    memory.py               notes kept across conversations
    devices.py              connects the home, gathers tools and the prompt's device list
    tools/base.py           Tool, ToolError, matching of spoken names
    tools/lights.py         the light tools, over any light system
    tools/hue.py            Hue bridge
    tools/plejd.py          Plejd mesh
    tools/sonos.py          play/pause/next, volume, grouping, starting music
    tools/spotify.py        Spotify as linked to Sonos: playlists, search
    tools/info.py           weather, news, Wikipedia, "tell me more", sums
    fakes.py                a pretend home for tests, --dry-run and the evaluation
    evaluate.py             scores a model on sample commands
    cli.py                  text harness, and the one-time pairing commands
    config.py
  satellite/src/satellite/
    client.py               state machine: idle -> listening -> waiting -> speaking
    audio.py                capture + playback (sounddevice)
    wakeword.py
    main.py  config.py
```

## Phases

1. **Text-only brain.** Hue pairing (press the bridge button once, store the app key), Sonos discovery, the tool set, the LLM tool-calling loop, driven from `cli.py`. Pick the LLM here.
2. **Voice loop on the Mac.** Satellite and brain both local: wake word, audio streaming, VAD, STT, streamed TTS. Microphone is muted while the assistant speaks, to stop it triggering itself (proper echo cancellation and interrupting the assistant come later).
3. **Brain on the PC.** Install on the PC with CUDA, point the Mac satellite at it, tune against the latency log.
4. **Raspberry Pi satellite.** Same satellite package on a Pi with a mic array and speaker; replies can optionally play on Sonos instead.
5. **Door camera greeting.** A Pi with a camera at the door does cheap local motion/person detection and sends frames only on an event; the brain runs face recognition (InsightFace) against enrolled faces and fires an `arrived` event that triggers a greeting and optional actions (lights on, music).

## Verification

- Phase 1: `uv run brain-cli "turn the living room lights to 30 percent"` and `"play something in the kitchen"` change the real devices; `brain-eval` runs the ~50 sample commands against a pretend home and prints accuracy and latency per model.
- Phase 2: say the wake word plus a command at the Mac; the device reacts and a reply is spoken; the timing line shows each stage.
- Phase 3: same test with the brain on the PC; end of speech to first audio under 1.5 s across 20 commands.
- Unit tests for the protocol, the tool loop, the pipeline, the server handshake and the tools against a pretend home (`uv run pytest`).

## Open points

- The PC runs Windows (latest). Phase 3 installs natively on Windows with CUDA; no WSL needed.
- On the Mac the LLM is served by LM Studio (already installed, OpenAI-compatible API on `localhost:1234`) instead of Ollama. The brain only needs a base URL and model name, so either works.
- Wake phrase: start with a stock openWakeWord phrase ("hey jarvis"); a custom phrase can be trained later.
