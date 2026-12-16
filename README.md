<p align="center"><img src="img/hobo.png" alt="Hobo" width="280"></p>

# Hobo

Local voice assistant: a satellite (mic, wake word, speaker) talks to a brain
(speech, LLM, home control). Plan and phases: [docs/plan.md](docs/plan.md).
Feature checklist: [docs/roadmap.md](docs/roadmap.md).

Phases 1 and 2 exist, with satellite and brain on one machine:

- Hue and Plejd lights, and Sonos playing Spotify, by voice or text.
- Weather, news headlines, Wikipedia and sums.
- A conversation: it remembers what was said, takes the answer to its own
  question without the wake word, and can keep listening for the next command.

## Setup

```sh
uv sync
uv run brain-hue-pair                 # once: press the bridge button when asked
uv run brain-spotify-link             # once: lets the brain play your Spotify music on Sonos
uv run brain-plejd-login              # once, if you have Plejd lights: fetches the mesh key
```

Plejd lights are controlled over Bluetooth, so the brain's machine must be within
Bluetooth range of at least one Plejd device. Run `brain-plejd-login` again after
adding or renaming devices in the Plejd app.

An OpenAI-compatible LLM server must be running (LM Studio or Ollama); set its
address and model under `[llm]` in `config/config.toml`. A request that gets no
answer is given up on after `timeout_s` (30 seconds); raise it for a model that
takes longer than that to load. Speech models download
themselves on first run: the voice into `models/`, Whisper into the Hugging Face
cache, and the wake word into the installed `openwakeword` package.

## Voice

```sh
uv run brain                          # terminal 1; add --dry-run for a pretend home
uv run satellite                      # terminal 2; then say "hey jarvis, ..."
```

The brain prints one timing line per command. Start the brain first: the
satellite opens the microphone once the brain has accepted it, and keeps trying
until then.

After a reply the assistant listens on, so the next command needs no wake word
(`keep_listening` under `[conversation]`). A few seconds of quiet, or a lone
"okay" or "thanks", ends that; so do `keep_listening_limit` commands in a row.

To test without a microphone,
`uv run satellite --wav-in command.wav --wav-out reply.wav` plays a 16 kHz mono
recording as if it were spoken and saves the reply. It exits with an error and
says why if the turn did not finish.

## Text

```sh
uv run brain-cli "turn off the kitchen lights"
uv run brain-cli                      # interactive prompt
uv run brain-cli --dry-run -v "..."   # pretend home, nothing real changes
uv run brain-eval --model A --model B # compare models: accuracy and speed
uv run pytest
```

For the weather, set the home's `latitude` and `longitude` under `[weather]`, in
`config/config.toml` or, to keep them out of git, in `config/secrets.toml`. The
news is read from the feeds listed under `[news]`.

Settings are in `config/config.toml`; keys are written to `config/secrets.toml`
(not in git). What you ask the assistant to remember is kept in
`config/memory.json` (not in git either). The folder can be moved with
`HOBO_CONFIG_DIR`, and the voice model's with `HOBO_MODELS_DIR`.
