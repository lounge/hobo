# Personal home assistant: satellite + brain

## Context

A private, fully local voice assistant. A **satellite** (Mac now, Raspberry Pi later) hears a wake word, streams speech to a **brain** (PC with RTX 4080 16 GB, 64 GB RAM), which transcribes it, decides what to do, acts on the home, and streams a spoken reply back. First proof of concept: control Hue lights and Sonos by voice, in English. Later: a door camera that recognizes you coming home and greets you. The project folder is empty, so this is a greenfield build.

Main goal besides function: it must feel fast. Target is under ~1.5 s from end of speech to the start of the spoken reply, with the light or speaker reacting before the reply is spoken.

## Decisions

- **Language: Python 3.12 for both parts, managed with `uv`.** Latency here is dominated by model inference and by streaming design, not by the host language, and every library needed (speech models, `aiohue`, `soco`) is Python-first. The satellite talks to the brain over a small language-neutral protocol, so it can be rewritten in Rust or Go for the Pi later if Python turns out too heavy there. Not doing that up front.
- **Brain location is just a URL.** The Mac (M5 Max, 128 GB) can run the whole brain itself, so phases 1-2 are developed on one machine and the brain moves to the PC in phase 3 with a config change.
- **Transport: one WebSocket per satellite**, JSON control messages plus binary audio frames (16 kHz mono 16-bit PCM up, 24 kHz PCM down). Message types include a generic `event` and `image` from day one so the camera fits later without a protocol change. Shared-secret token, LAN only.
- **Thin satellite.** It does only: microphone capture, wake word, streaming, playback. All heavy models live on the brain, which keeps the Pi version cheap.

## Pipeline

| Stage | Where | Choice | Budget |
|---|---|---|---|
| Wake word | satellite | openWakeWord (ONNX, runs on a Pi) | always on |
| End-of-speech detection | brain | Silero VAD, ~400 ms of silence | 400 ms |
| Speech to text | brain | faster-whisper (`distil-large-v3` / `large-v3-turbo`, CUDA on the PC, CPU on the Mac) | ~150 ms |
| Intent + reply | brain | Local LLM with tool calling behind an OpenAI-compatible API (Ollama), ~8B-class model kept loaded | ~300 ms to tool call |
| Home control | brain | `aiohue` (Hue local API v2), `soco` (Sonos) | ~100 ms |
| Text to speech | brain | Kokoro, synthesized and streamed sentence by sentence | ~150 ms to first audio |

The exact LLM is picked by measurement in phase 1 (a few candidates, scored on tool-call accuracy over ~30 sample commands and on time to first tool call). STT, LLM and TTS each sit behind a small interface so a model can be swapped without touching the pipeline.

Speed rules built in from the start:
- Everything streams; nothing waits for a full result when a partial one is usable.
- The tool call executes as soon as it is parsed, before the reply is generated or spoken.
- Models stay loaded in VRAM; the system prompt (with the room and device list) is kept short and stable so it stays cached.
- Every turn logs a per-stage timing line (wake, end of speech, transcript, tool call, first audio), so tuning is based on numbers.

## Hue connection

The bridge is a BSB002 (square, second generation) at `192.168.0.6`, which supports the current local API (v2). Everything stays on the LAN; no Philips cloud account is involved.

1. **Pair once.** A `brain-hue-pair` command asks you to press the round button on the bridge, then within 30 s sends `POST https://192.168.0.6/api` with `{"devicetype": "home_assistant#brain", "generateclientkey": true}`. The bridge returns an app key, which is stored in `config/` (git-ignored). It does not expire.
2. **Talk to it.** All calls go to `https://192.168.0.6/clip/v2/resource/...` with the header `hue-application-key: <key>`: `light`, `grouped_light` (a whole room or zone in one call), `room`, `zone`, `scene`. The `aiohue` library wraps this.
3. **Stay in sync.** The bridge pushes state changes over a server-sent event stream (`/eventstream/clip/v2`), so the brain always knows current light state without polling, including changes made from the Hue app or wall switches.
4. **Find it.** The bridge uses DHCP, so the brain stores the bridge ID (`0000000000000000`) and locates it by mDNS (`_hue._tcp`) at startup, with `192.168.0.6` as the configured fallback. A DHCP reservation in the router is still worth setting.
5. **TLS.** The bridge serves a certificate signed by Signify's private root, not a public one; `aiohue` handles this, and the bridge ID is checked against the certificate.

At startup the brain reads rooms, zones, lights and scenes from the bridge and puts their names into the LLM prompt, so "living room" or a scene name resolves to the right resource.

## Layout

```
home_assistant/
  pyproject.toml            uv workspace
  packages/
    protocol/               message types shared by both sides
    brain/
      server.py             WebSocket server, one session per satellite
      pipeline.py           VAD -> STT -> LLM -> tools -> TTS, with timings
      stt.py  llm.py  tts.py
      tools/hue.py          list lights/rooms, on/off, brightness, color, scenes
      tools/sonos.py        play/pause/next, volume, favorites, grouping
      devices.py            discovery + room/device registry fed to the prompt
      cli.py                text-in, text-out harness (no audio)
    satellite/
      main.py               state machine: idle -> listening -> speaking
      audio.py              capture + playback (sounddevice)
      wakeword.py
      client.py             WebSocket client, reconnect
  config/                   brain URL, token, Hue app key, model names
```

## Phases

1. **Text-only brain.** Hue pairing (press the bridge button once, store the app key), Sonos discovery, the tool set, the LLM tool-calling loop, driven from `cli.py`. Pick the LLM here.
2. **Voice loop on the Mac.** Satellite and brain both local: wake word, audio streaming, VAD, STT, streamed TTS. Microphone is muted while the assistant speaks, to stop it triggering itself (proper echo cancellation and interrupting the assistant come later).
3. **Brain on the PC.** Install on the PC with CUDA, point the Mac satellite at it, tune against the latency log.
4. **Raspberry Pi satellite.** Same satellite package on a Pi with a mic array and speaker; replies can optionally play on Sonos instead.
5. **Door camera greeting.** A Pi with a camera at the door does cheap local motion/person detection and sends frames only on an event; the brain runs face recognition (InsightFace) against enrolled faces and fires an `arrived` event that triggers a greeting and optional actions (lights on, music).

## Verification

- Phase 1: `uv run brain-cli "turn the living room lights to 30 percent"` and `"play something in the kitchen"` change the real devices; a script runs the ~30 sample commands and prints accuracy and latency per model.
- Phase 2: say the wake word plus a command at the Mac; the device reacts and a reply is spoken; the timing line shows each stage.
- Phase 3: same test with the brain on the PC; end of speech to first audio under 1.5 s across 20 commands.
- Unit tests for protocol encoding and for the tools against fake Hue/Sonos clients (`uv run pytest`).

## Open points

- The PC runs Windows (latest). Phase 3 installs natively on Windows with CUDA; no WSL needed.
- On the Mac the LLM is served by LM Studio (already installed, OpenAI-compatible API on `localhost:1234`) instead of Ollama. The brain only needs a base URL and model name, so either works.
- Wake phrase: start with a stock openWakeWord phrase ("hey jarvis"); a custom phrase can be trained later.
