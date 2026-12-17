<p align="center"><img src="img/hobo.png" alt="Hobo" width="280"></p>

# Hobo

Local voice assistant: a bindle (mic, wake word, speaker) talks to Hobo
(speech, LLM, home control). What it can do and what is still to come:
[roadmap.md](roadmap.md).

So far, with a bindle and Hobo on one machine:

- Hue and Plejd lights, and Sonos playing Spotify, by voice or text.
- Weather, news headlines, Wikipedia and sums.
- Timers, alarms and reminders, which it says by itself when they run out.
- Sight: "what do you see?" is answered from a picture the bindle's camera takes.
- A conversation: it remembers what was said, takes the answer to its own
  question without the wake word, and can keep listening for the next command.
- A greeting by the time of day: "hello" at seven is answered "good morning".

## Setup

```sh
uv sync
uv run hobo-hue-setup                # once: press the bridge button when asked
uv run hobo-spotify-setup            # once: lets Hobo play your Spotify music on Sonos
uv run hobo-plejd-setup              # once, if you have Plejd lights: fetches the mesh key
```

Plejd lights are controlled over Bluetooth, so Hobo's machine must be within
Bluetooth range of at least one Plejd device. Run `hobo-plejd-setup` again after
adding or renaming devices in the Plejd app.

An OpenAI-compatible LLM server must be running (LM Studio or Ollama); set its
address and model under `[llm]` in `config/config.toml`. A request that gets no
answer is given up on after `timeout_s` (30 seconds); raise it for a model that
takes longer than that to load. Give the model room: the prompt with the tools
is about 2600 tokens, and LM Studio loads a model with a context of 4096 unless
told otherwise, shared by the requests it runs at once. `lms load` with the
model's name and `--context-length 16384` is enough. Hobo warns at startup when
there is too little. It drops the oldest half of a conversation once that
takes more than six tenths of the context, by the model server's own count;
LM Studio is asked how much there is, and for another server it is `context`
under `[llm]`. Should a conversation outgrow the context all the same, it is
started afresh rather than failing. Speech models download
themselves on first run: the voice into `models/`, Whisper into the Hugging Face
cache, and the two models openWakeWord needs for any wake word into the
installed `openwakeword` package.

## Voice

```sh
uv run hobo                          # terminal 1; add --dry-run for a pretend home
uv run bindle                        # terminal 2; then say "hey hobo, ..."
```

Hobo prints one timing line per command. Start Hobo first: the
bindle opens the microphone once Hobo has accepted it, and keeps trying
until then.

After a reply the assistant listens on, so the next command needs no wake word
(`keep_listening` under `[conversation]`). A few seconds of quiet, or a lone
"okay" or "thanks", ends that; so do `keep_listening_limit` commands in a row.

To interrupt it while it is working or talking, just say "stop" (or "shut up",
"never mind", "be quiet"): it falls silent at the first one it hears, while you
are still talking, and listens on, so "stop, stop, what's Africa?" is answered
with Africa. A "stop" that lands on a loud word of the reply can be lost, so it
may take a second one. "No, ..." silences it once you have finished saying it;
say what you meant again when it is quiet. With `pause_on_speech` under
`[conversation]` the reply is held as soon as you are heard to begin with "no",
"wait" or its name, so that the rest of what you say is heard without its voice
on top of yours, and "no, turn on the kitchen lights" or "Hobo, what's the
time" is done without being said again. If you were talking to someone else
("nobody knows"), it plays on from where it stopped when you have finished.
Other talk and music in the room do not hold it. The wake word
interrupts too, and what follows it is the new command: "hey hobo, what is
Gothenburg". This relies on echo cancellation, which takes the assistant's own
voice out of what the microphone hears; with `echo_cancel = false` under
`[bindle]` only the wake word interrupts a reply, and `interrupt = false`
switches it all off.

"Set a timer for ten minutes", "set a pasta timer for eight minutes", "remind me
at seven to call mom" and "wake me at 6:30 tomorrow" set a timer, and
"how long is left?" and "cancel the pasta timer" ask about one and end it.
"Turn off the bedroom lights in ten minutes" and "play some music at nine" are
put off the same way, and done then without a word; only if it could not be
done does the assistant say so.

When a timer runs out the bindle it was set from chimes and says so, without the wake
word: after the command or reply that is under way, never into it. "Stop" over
it silences it. The wake word does too, and it is then said once more after
your command, in case it was cut off before you heard what it was. "At seven"
is the next seven o'clock, morning or evening, unless you say which, and the
reply names the time it took. Timers are kept in `config/timers.json`, so they
outlast a restart of Hobo; one that ran out meanwhile, or while no bindle was
connected, is said as soon as one is. Nothing rings until it is stopped: it is
said once. The chime before it is `chime` under `[timers]`: `false` for the
words alone, or the path of a 16-bit WAV file of your own, of which at most
five seconds are played.

"What do you see?", "what am I holding?" and "is there anyone at the door?" are
answered from a picture, taken at that moment by the camera of the bindle you
are talking to. It needs `camera` under `[bindle]` and a model that takes
pictures as `model` under `[vision]`. The camera is named by its number, and
macOS asks once, when the bindle starts, whether the terminal may use it. A Mac
numbers a nearby iPhone before its own camera: the Mac's is `1` while the phone
offers itself (Continuity Camera) and `0` once that is switched off on the
phone. A picture that comes out black is not sent; the assistant says it could
not look.

The model that sees is a second one on the same server as the one that talks.
It only ever gets the picture and the question, so the one that talks can stay
small and fast, and its answer is spoken as it is, while it is being written.
Keep both loaded: LM Studio by default unloads one to load the other, and a
look then takes ten seconds, not three. `lms load` with the vision model's name
loads it to stay, until LM Studio is restarted. Most of what is left is the
camera, which needs a second or two to open and find its exposure, longer in a
dim room. A picture is taken only when a command asks for one, it goes to Hobo
and that model and nowhere else, and it is not kept.

Replies can be spoken by a Sonos speaker in place of the bindle's own: name the
room as `sonos_room` under `[bindle]`. The reply plays over the music there,
which the speaker turns down for it and up again after, and the queue is left
as it was. Over such a reply only the wake word interrupts: the room's sound
cannot be taken out of what the microphone hears, so a plain "stop" is not
listened for. The speaker fetches the reply from Hobo, which for that opens
`audio_port` under `[server]` (8766) on the local network, with or without a
`token`; the system's firewall may ask to allow it. Each reply has an address
that cannot be guessed and is gone when the reply is over. A room that is not
found, or a speaker that cannot play such clips (Sonos S1), is said in Hobo's
log, and the bindle then speaks as before. To try a room without the rest:

```sh
uv run python -m hobo.clips "Living Room"
```

The wake word is "hey hobo". Its model comes with the bindle
(`packages/bindle/src/bindle/hey_hobo.onnx`), so a new machine needs nothing
more. `wake_threshold` under `[bindle]` trades missed calls against false ones,
and `wake_word` can be the path of another openWakeWord `.onnx` model instead.

The model was trained with `tools/train_wake_word.py`:

```sh
uv run tools/train_wake_word.py all --recordings me.m4a \
    --out packages/bindle/src/bindle/hey_hobo.onnx
```

It downloads about 28 GB into `models/wake-word-training/`, has some thousand
synthetic voices say the phrase, and takes an hour or two on the Mac. A
recording is optional and helps a great deal: one file of you saying the phrase
fifty times, with a pause after each. Give one for each person who will talk to
it. It ends with a test on voices, takes of the recording and ten hours of talk
that had no part in the training. The model may not be used commercially: the
2000 hours of other speech it is trained against are licensed CC BY-NC-SA.

To test without a microphone,
`uv run bindle --wav-in command.wav --wav-out reply.wav` plays a 16 kHz mono
recording as if it were spoken and saves the reply. It exits with an error and
says why if the turn did not finish.

## Text

```sh
uv run hobo-cli "turn off the kitchen lights"
uv run hobo-cli                      # interactive prompt
uv run hobo-cli --dry-run -v "..."   # pretend home, nothing real changes
uv run hobo-eval --model A --model B # compare models: accuracy and speed
uv run pytest
```

For the weather, set the home's `latitude` and `longitude` under `[weather]`, in
`config/config.toml` or, to keep them out of git, in `config/secrets.toml`. The
news is read from the feeds listed under `[news]`.

Settings are in `config/config.toml`; keys are written to `config/secrets.toml`
(not in git). What you ask the assistant to remember is kept in
`config/memory.json`, and its timers in `config/timers.json` (not in git
either). The folder can be moved with
`HOBO_CONFIG_DIR`, and the voice model's with `HOBO_MODELS_DIR`.
