# Roadmap

What Hobo does, what was tried and dropped, and what is still to come.

Every tool added to the prompt costs the LLM speed and accuracy: run
`uv run hobo-eval` when adding one. The score moves by a command from run to
run; the last full run was 128 of 130 with Qwen3.5 35B A3B (MLX).

## Done

### Listening and talking

- [x] Wake word "hey hobo", our own model, shipped with the bindle (openWakeWord, and microWakeWord to compare)
- [x] End-of-speech detection (Silero VAD); a command may be 15 s from its first word
- [x] Reply spoken sentence by sentence while it is still being written; the action fires before the reply
- [x] A chime as the bindle starts listening; the command is sent under it, which neither Silero nor Whisper minds
- [x] Follow-up questions answered without the wake word; "no", "not now" or "nothing else" ends them without the model
- [x] `keep_listening` (off by default): the next command after any reply needs no wake word, up to `keep_listening_limit` in a row. A lone "yes", which music and talk are heard as, is no command; to a question it is the answer
- [x] Interrupt with "stop" or the wake word, over a reply or while working. "Stop the music" over a reply is that whole command
- [x] Hold a reply when someone says "no", "wait" or "hobo" over it (`pause_on_speech`), and play on if it was not for Hobo. A command said over it is done without repeating it
- [x] Echo cancellation on the bindle (44 dB, its reference resampled as one stream)
- [x] Turn numbers in the protocol, so leftovers of an interrupted turn are dropped
- [x] Conversation: the last 40 messages, fresh after 3 minutes of quiet, oldest half dropped near the context limit
- [x] A command said again is done again: what was done for it before is left out of the conversation, or the model gave its first reply ("it has been deleted") and did nothing
- [x] Messages to another room ("tell the kitchen dinner is ready", "tell everyone ..."): said on the bindle there after the chime, once nobody is talking to it, with the room they are from. The one who asked is answered at once. No command lost in `hobo-eval`, and no slower
- [x] Long-term memory: "remember that ..." / "forget ..."
- [x] Greeting by time of day
- [x] A British voice, `bf_emma`, which says its words the British way, not "tomayto" and "skedule" (as do the other `b` voices)
- [x] A bindle knows its room (`room`): lights, scenes and music with no room named are for there
- [x] A bindle goes by its machine's name; a wrong token stops it with a message
- [x] Encrypted beyond its own machine: bindles over `wss://`, the dashboard over HTTPS, trusted by Hobo's own certificate authority, which can vouch for home names only

### Home

- [x] Lights (Hue and Plejd): on/off, brightness, colour, warmth, scenes, per room, zone or home; which are on; undo; "partly done" when one system fails
- [x] Music (Spotify on Sonos): artist, album, song, playlist, radio or genre; pause, skip, volume, shuffle, repeat; what's playing
- [x] Sonos rooms: group and ungroup; music in a named room plays there alone; long playlists queued in the background, with retries; a speaker that does not answer is left out
- [x] A room named only for the lights is not the music's: "dim the living room and pause the music" pauses wherever the music is
- [x] The same music in several rooms in one breath ("jazz in the kitchen and the living room") plays in step: the model makes a call for each, and the rooms after the first join it
- [x] Music in a room that leads others that play: Spotify's first tracks are fetched while the room leaves them, as Sonos takes 1 to 10 s to hand them its music
- [x] Move the music to another room ("move the music to the living room"): it plays on there from where it was, and stops in every room it played in, or only in the room named to move it from. The new room joins first, so it is never silent; the answer waits for a room that led others to hand them the music (10.3 s measured). The model grouped the rooms and left the old one playing, or took the new one out of the music
- [x] A song or album said with its artist ("Free Bird by Lynyrd Skynyrd") is that artist's, and "playlist" passed on in a name ("playlist music") is left out of it

### Timers

- [x] Timers, alarms and reminders: by length or time of day, named, recurring on chosen days, listed, cancelled by name, time or days, kept across restarts
- [x] Something to do later ("turn off the lights in ten minutes"), and alarms that do something as they ring
- [x] Timers and alarms ring until "stop" (a timer a number of times if `ring_times` says), reminders chime; each sound can be a WAV file of one's own
- [x] Said on the bindle they were set from, once it is free, side by side with other bindles' timers
- [x] Right across clock changes and a sleeping Mac
- [x] The model's odd ways of passing a time (`at: Sunday`, 19 hours for "at seven") are taken as meant; commands it made up are dropped and it is told
- [x] A 24-hour clock (`[timers] clock`): "at 7" is 07:00 and "at 19" 19:00, whichever the model made of it, so "wake me at 7" said at noon is the morning
- [x] What was said, where the model passes on less: "cancel the 8 o'clock alarm" passed as "alarm" with two set, a reminder passed as a timer's name, days made part of an alarm's name ("weekend alarm")

### Information

- [x] Time and date, said on the 24-hour clock (a model moved it to 12 hours), weather (Open-Meteo), news headlines, Wikipedia, "tell me more", calculator

### Camera

- [x] "What do you see?": a picture from the bindle's camera, read by a separate vision model, in about 3 s (was 11)
- [x] A plain "what do you see?" looks without leaving it to the model
- [x] The model that talks also looks: it read a whole shopping list where `qwen3.5-9b` read half, and begins in 0.3 s, not 0.9

### Rude mode

- [x] Same commands, with the reply reworded in a request of its own: a groan, swearing, an insult. 78 of 80 in `hobo-eval --rude`, as in normal mode. What the camera saw too
- [x] "Normal mode" ends it without the model, which heard "rude mode" as "Brood Mode". The conversation starts afresh from there: the replies it kept were the plain ones, yet curt enough ("What else do you want?") for the model to carry on so in normal mode
- [x] A command after "What do you want now?", which ends nearly every reply in rude mode, is heard alone. It was heard with all those since the last reply that asked nothing, as an answer goes with its command ("Which room?"): the camera was asked "What are you doing? Okay. What do you see?", and music would go to a room named turns before. Offers of more are told from questions about the command (`awaits_answer`)

### Dashboard

- [x] A web page on Hobo's machine: bindles, turns with timings and tool calls, a chart of time to first word, timers, rooms, what plays, the log, each bindle's conversation, the wake word model
- [x] Live over server-sent events; React and shadcn/ui, with the built page in git
- [x] The last 50 turns kept in `config/turns.jsonl`
- [x] On a phone, over HTTPS (`dashboard_host`): the token given once, for a cookie made from it

### LM Studio

- [x] Qwen3.5 35B A3B (MLX) in place of `qwen3-8b`: 119 of 121 against 120, 490 ms to the tool call against 410, 640 ms a turn against 690, and a light and the weather in one breath. Its thinking is off by a line in its chat template, as it ignores `reasoning_effort`. `qwen3-8b` stays on `feature/hobo-pc-qwen-8b`, for the PC. The numbers: [docs/model-comparison.md](docs/model-comparison.md)
- [x] Hobo loads its models there itself, the one that talks with room for a conversation, and again if LM Studio restarts or the model is loaded anew with less; a change of context is followed without a restart
- [x] It says so, in the log from the start and on the dashboard, when the model thinks before it answers: an update of LM Studio or of the model may bring its chat template back as it was, and each reply would be a second slower without a word

### Testing

- [x] Pretend home (`--dry-run`) and model comparison (`hobo-eval`)
- [x] Checks that could not fail now can (typecheck, `innerHTML`, refused tool calls, the speaker wait)

## Tried and dropped

Most prompt rewordings that fixed one case broke another.

- **Hobo on the PC** (RTX 4080, 16 GB): the 35B is larger than its card, and LM Studio has no MLX there. The Mac has the memory and is quieter, so Hobo runs there. `feature/hobo-pc-qwen-8b` (`qwen3-8b`, 121 of 122 on its last run) is kept as it was on 19 December 2026
- **A room handing the rooms it leads to another the Sonos app's way** (`DelegateGroupCoordinationTo`), to leave them sooner: 3.1 and 10.6 s, against 2.3 and 7.6 s for leaving them as now
- **Replies spoken by the room's Sonos speaker** (`speak_in_room`): removed, as each bindle is to have a speaker of its own. It meant no "stop" over a reply and a port open on the network
- **Holding a reply at the first sound of a voice:** music in the room held every reply
- **Rude mode, insults in the system prompt:** three music commands lost once a speaker was called Living Room, and each rewording that mended one broke another. `qwen3-14b` with them did 37 of 80
- **Rude mode, other tries:** the rude request at the end of the conversation (read aloud one time in four), a higher temperature (two commands lost), a sigh made of noise
- **`set_timer`'s command as "only if the user said something to do":** two other cases then failed 10 in 10
- **One model to talk and to look, `qwen3.5-9b`:** 68 of 74 against 72, three times slower. Qwen3.5 35B A3B now does both
- **Other models,** untuned, against `qwen3-8b`'s 120: `qwen3.5-9b` 107, `qwen3-14b` 105, `gpt-oss-20b` 111, Qwen3 30B A3B 2507 96 (it said it had done things it had not). Qwen3.5 35B A3B as GGUF did 121 once tuned, but 300 ms slower to each tool than as MLX, as llama.cpp reuses less of its cache of the prompt

## Talking

- [ ] In a long conversation each reply ends with an offer ("Let me know if ..."), inviting a "yes" that means nothing
- [ ] Remember things without being asked
- [ ] Unknown rooms: "lights in the garage" is answered "already on" without a tool call. A prompt line fixes it but costs two music commands; try a larger model
- [ ] Rude mode: a sigh that sounds like one (a WAV file); the command after a long reply is sometimes slow to its tool (0.9 to 1.5 s, 0.4 usual)

## Timers

- [ ] Skip one day of a recurring alarm ("no alarm tomorrow")
- [ ] Reminders beyond the coming week ("on the 3rd")
- [ ] "In ten seconds, turn on the lights" is done at once. Rewording the tool made "wake me at 7" a command
- [ ] A named timer mid-conversation is sometimes given a command nobody asked for, and then does that instead of ringing

## Music

- [ ] "Repeat this song" is answered "which song?". Naming it in the tool's description fixed it, and made "previous track" name a room
- [ ] Music for a mood ("something calm for dinner"): only `GENRES` or `kind="genre"` work. An example in the tool's description cost two commands
- [ ] Music in a room that leads others that play waits 1 to 10 s for Sonos to hand them its music, and so does music moved from such a room; the reply could come before. Once, after several handovers in a row, the rooms left behind stopped instead of playing on

## Information

- [ ] Web search (Wikipedia answers a name better than a question)
- [ ] The 35B looks up even what it knows ("the capital of Australia"), a second more
- [ ] Read an article from a link sent from the phone
- [ ] Avanza

## Camera

- [ ] A look takes about 3 s: 1.3 s for the camera's exposure, 0.8 s for the model. Warming the camera at the wake word would save most, but light it every command
- [ ] Choose the camera by name, not number
- [ ] Act on a picture nobody asked for (motion, a doorbell)
- [ ] Door camera greeting

## Devices

- [ ] PS5: wake it from rest, say whether it is on, resting or off
- [ ] Send things to the phone ("send that to my phone")

## Bindles

- [ ] ESP32-S3 bindle (Waveshare ESP32-S3-Audio-Board, ~$17: ESP32-S3R8, 16 MB flash, 8 MB PSRAM, ES8311 codec, ES7210 and two microphones, 7 RGB LEDs, an RTC; ESP-IDF 5.5.1 or later): firmware in C as a second client of the same protocol, with microWakeWord and ESP-SR's echo cancelling. The Python bindle stays the reference. Its settings are written over USB by `hobo-board-setup` into its NVS partition `bindle`, and its listening chime into a partition `chime`, played from flash: the two notes from `protocol.sounds`, a WAV of one's own, or none, with no new firmware. The layout of both is in `board.py`. It reaches Hobo over `wss://`, trusting `hobo-ca.pem` kept in its settings rather than compiled in, so that a new authority needs no new firmware. Mbed TLS reads Hobo's certificates (`test_tls.py` checks): 3.6 (ESP-IDF 5) and 4.3 (ESP-IDF 6) connected to Hobo by name and by address, over TLS 1.2 and 1.3, and refused another authority, on 19 December 2026 with their `ssl_client2`. Neither holds the signer to home names, which matters little, as a board trusts Hobo alone; with certificate dates checked, the clock must be set by SNTP before it connects. The firmware so far (`firmware/`, ESP-IDF 5.5.7) reads its settings, joins the Wi-Fi, connects over `wss://`, says hello and sends a recorded command. `hobo-board-setup --firmware` puts it on a board with its settings in one go. Under ESP-IDF's QEMU (`firmware/qemu.py`), against a Hobo with the pretend home, on 19 December 2026: heard and answered, and a wrong token and another authority each stopped it with a word on what to do. Its turns are as quick as the Python bindle's on the same recording, woken at once, to within a few milliseconds over six turns each: Hobo heard the command out 0.33 s after it, and the reply began 1.56 s after it. Until it sent the recording's last frame whole, filled out with quiet, it was a frame (80 ms) behind, as Hobo counts the quiet after a command in samples. `firmware/tests/test_firmware.py` runs it so with `uv run pytest`: a turn, a wrong token and another authority, three boards side by side in about 7 s. Still to come, with the board: the microphone and speaker (ES7210, ES8311), microWakeWord, echo cancelling, the LEDs. QEMU's ESP32-S3 has no USB, so its build leaves the USB-serial port out: its monitor waited for ever at startup for a clock calibration QEMU does not emulate
- [ ] ESP32-S3 bindle updates over Wi-Fi (OTA): ESP-IDF updates itself from an HTTPS address, and Hobo already serves HTTPS, so it could offer the firmware to the boards itself. The cable only for the first flash
- [ ] ESP32-S3 camera: a picture on motion, from a PIR sensor
- [ ] Raspberry Pi bindle
- [ ] A Pi wakes whatever runs Hobo from sleep
- [ ] A better "hey hobo": it hears the recorded voice nine times in ten, strangers eight. Retrain with each person's voice, and with TV and music

## System

- [ ] The reply's own words get into what is heard over it ("the remote Arctic island" heard as "No, Arctic Island")
- [ ] A "stop" over a reply is sometimes lost: WebRTC's echo canceller mutes the microphone while the speaker is loud. A plain adaptive filter did better in simulation
- [ ] A command said over a reply without "no", "wait" or "hobo" first is ignored, as it could be the room
- [ ] Tidy the long parts, once a bindle has run on its own hardware for a while, least risky first: the music half of `sonos.py`, the camera out of `Session`, `Assistant._answer`, holding and overhearing out of `Session`, and `_say_unasked` with a reply's `speak`
