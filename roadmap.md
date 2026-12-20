# Roadmap

What Hobo does, what was tried and dropped, and what is still to come.

Every tool added to the prompt costs the LLM speed and accuracy: run
`uv run hobo-eval` when adding one. The score moves by a command from run to
run; the last full run was 128 of 130 with Qwen3.5 35B A3B (MLX). The two lost
are timer cases that fail every time, listed with what is still to come for timers.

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
- [x] Hobo's `[rooms]` puts a bindle in a room by its id, over the room it says, read as each bindle connects: a board carried to another room needs neither flashing nor a restart of Hobo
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
- [x] "Set a kitchen timer" came named "Kitchen timer", and was the "Kitchen timer timer" on the dashboard and when it rang: a timer's name loses the word, as an alarm's does, and the dashboard shows a named timer by its name alone, as it does an alarm, and a reminder without "reminder:" before it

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
- [x] On a phone, over HTTPS (`dashboard_host`): the token given once, for a cookie made from it. The chart is taller there, over the last 25 turns, with each label of its legend on one line
- [x] Login takes one token at a time and answers a wrong one slowly; its cookie is `__Host-` (this host, HTTPS, every path), and every answer, refusals too, carries the page's content policy
- [x] For a screen reader and without colour: the log's warnings and errors say so in words, Hobo going away and a wrong token are read out, each turn's button is named by what was heard, a timer tabbed to shows it
- [x] What Hobo sends and what the page reads are checked against each other (`test_dashboard.py` reads `state.ts`)
- [x] Each bindle's ring of lights, as a board shows it, worked out by Hobo (`Session._light`, as `light_up` in `bindle.c`), for the Mac's bindle too: seven dots, moving as a board's do, and still for a browser that asks for less motion. Violet (`--answer`) joins the palette for a bindle listening for an answer, and takes the place of blue for "hearing it" in the chart and each turn's bar. The bindles with a token of their own that are not connected are listed, offline, or red when the last try was turned away for a wrong token (`Engine.turned_away`). What only a board knows, a certificate it refused or a turn it gave up on, the page cannot show
- [x] A tool call that failed, shown on its turn in red, is a warning in the log too, where it was an info line that the warnings and errors filters left out. A tool that broke is an error, as before

### ESP32-S3 bindle

- [x] Firmware in C on ESP-IDF 5.5.7 (`firmware/`), a second client of the same protocol, with the Python bindle as the reference: it reads its settings, joins the Wi-Fi, connects over `wss://`, says hello and sends a recorded command
- [x] `hobo-board-setup` writes a board's settings and its listening chime over USB, with `--firmware` the firmware too. The chime is played from flash (the two notes from `protocol.sounds`, a WAV of one's own, or none), and `hobo-ca.pem` is kept in the settings rather than compiled in, so neither needs new firmware
- [x] Mbed TLS reads Hobo's certificates (`test_tls.py`): 3.6 (ESP-IDF 5) and 4.3 (ESP-IDF 6) connected by name and by address, over TLS 1.2 and 1.3, and refused another authority. Neither holds the signer to home names, which matters little, as a board trusts Hobo alone
- [x] Under ESP-IDF's QEMU (`firmware/qemu.py`), against the pretend home: heard and answered as quickly as the Python bindle on the same recording (Hobo heard the command out 0.33 s after it, and the reply began 1.56 s after it), and a wrong token or another authority stops it with a word on what to do
- [x] Its turns, as the Python bindle takes them (`bindle.c` follows `client.py` step for step): the wake word, the answer to a question without it, "stop" and the wake word over a reply, a reply held while someone talks over it and played on, what Hobo says unasked, turn numbers, and the link made again. The reply waits in PSRAM. Stand-ins for the microphone and speaker until the board's are read: under QEMU, `wake` and `say` typed on its console. `test_firmware.py` runs seven boards side by side, each against a Hobo of its own, in about 20 s
- [x] Its wake word: the Mac bindle's `hey_hobo.tflite`, built in with its manifest, on TensorFlow Lite Micro (esp-tflite-micro) and microWakeWord's front end (ESPHome's esp-micro-speech-features). Its features are the Mac's value for value, and under QEMU it wakes to "Hey Hobo" in Hobo's voice on the frame the Mac wakes on, or the next, and not to the command alone. 6 ms of each 80 ms frame under QEMU; 26 KB for the model and 0.8 KB for its state
- [x] A Hobo not yet started is no longer taken for a certificate the board refused: the WebSocket client's first error carries whatever was on the stack where TLS's verdict goes
- [x] A long reply ("tell me about Africa") fits: Hobo sends a reply at most 20 s ahead of the bindle's speaker (`REPLY_AHEAD_SECONDS`), where it sent all of it as fast as it was made, which could fill a board's 87 s queue and lose the rest
- [x] A board comes back after Hobo restarts: the WebSocket client stopped for good once Hobo closed the connection, as it does when it stops, until `enable_close_reconnect`. Found under QEMU, by a test that takes Hobo away half-way through a reply
- [x] Its memory, logged each time it falls idle and measured under QEMU through turns and Hobo restarting: nothing kept from one turn or connection to the next, 146 KB of internal RAM free at the least (189 KB when idle), and every stack at least 700 bytes short of full (ESP-IDF's event task the closest; TLS leaves 4 KB of its 8 KB)
- [x] Its ring of lights (`lights.c`, Espressif's `led_strip`): cyan as it listens, one going round while Hobo works, white as it speaks, violet as it waits for an answer, amber when something was not done or the turn went wrong (and 3 s after) or Hobo cannot be reached, red when it must be set up again. Hobo says which replies asked something and which say what was not done (`asked` and `failed` in `speak_end`, left out when unset, so older boards and Hobos are unaffected), and `hobo-board-setup --lights` sets how bright, 0 to 100 (a new optional key: boards set up before light at 30). Decided once each time round the bindle's loop, so a `listening_end` and a `speak_start` arriving together do not flicker by. Under QEMU, whose RMT never finishes a frame (the board waited for ever at startup), they are only logged, and the test reads that log. The ring keeps what it showed through a restart, so the first frame is always drawn

### Security and keeping going

- [x] Each bindle its own token (`[bindles]` in `secrets.toml`; `hobo-bindle-token`, and `hobo-board-setup` writes it): one lost or stolen is shut out with `--new` alone. A wrong token is answered after a wait, and few unknown bindles try at once
- [x] Settings spelt wrong or of the wrong kind stop Hobo with the file and what was meant, where a section spelt wrong was not read at all; a token with spaces round it is refused
- [x] What runs beside the turns, ringing the timers and keeping the models loaded, starts again after a failure, and says so; it stopped for good
- [x] A bindle that connects anew goes on with its conversation, and a message for another room waits for it to come back
- [x] A tool still running when the model's stream broke is waited for and kept in the conversation, where its call was left without a result and the model server refused every request after
- [x] A held reply whose bindle never says `resume` or `stop` is let go of after `HOLD_LOST_SECONDS`, where Hobo was busy with it until the bindle reconnected
- [x] Music "everywhere" and lights in several systems say what was done and where it failed, room by room; a speaker that does not answer no longer stops the rest; volume and brightness said as "40%" are taken
- [x] A page Wikipedia or the news link to is fetched only from a public address, checked on the connection itself, so a name that answers otherwise when fetched gets no further

### LM Studio

- [x] Qwen3.5 35B A3B (MLX) in place of `qwen3-8b`: 119 of 121 against 120, 490 ms to the tool call against 410, 640 ms a turn against 690, and a light and the weather in one breath. Its thinking is off by a line in its chat template, as it ignores `reasoning_effort`
- [x] Hobo loads its models there itself, the one that talks with room for a conversation, and again if LM Studio restarts or the model is loaded anew with less; a change of context is followed without a restart
- [x] It says so, in the log from the start and on the dashboard, when the model thinks before it answers: an update of LM Studio or of the model may bring its chat template back as it was, and each reply would be a second slower without a word

### Testing

- [x] Pretend home (`--dry-run`) and model comparison (`hobo-eval`)
- [x] What `hobo-board-setup` writes is checked against the room the firmware has for it (`settings.h`), and `hobo-eval` matches each expected action to one done

## Tried and dropped

Most prompt rewordings that fixed one case broke another.

- **A challenge and answer with HMAC in place of sending the token:** TLS with Hobo's own authority already keeps the token from anyone listening and proves Hobo to the bindle, which is what it would add. What was missing was a token for each bindle, so that one taken from a board does not open the others
- **Hobo on the PC** (RTX 4080, 16 GB): the 35B is larger than its card, and LM Studio has no MLX there. The Mac has the memory and is quieter, so Hobo runs there. `feature/hobo-pc-qwen-8b` (`qwen3-8b`, 121 of 122 on its last run) is kept as it was on 19 December 2026
- **A room handing the rooms it leads to another the Sonos app's way** (`DelegateGroupCoordinationTo`), to leave them sooner: 3.1 and 10.6 s, against 2.3 and 7.6 s for leaving them as now
- **Replies spoken by the room's Sonos speaker** (`speak_in_room`): removed, as each bindle is to have a speaker of its own. It meant no "stop" over a reply and a port open on the network
- **Holding a reply at the first sound of a voice:** music in the room held every reply
- **Rude mode, insults in the system prompt:** three music commands lost once a speaker was called Living Room, and each rewording that mended one broke another. `qwen3-14b` with them did 37 of 80
- **Rude mode, other tries:** the rude request at the end of the conversation (read aloud one time in four), a higher temperature (two commands lost), a sigh made of noise
- **`set_timer`'s command as "only if the user said something to do":** two other cases then failed 10 in 10
- **Other models,** untuned: `qwen3.5-9b`, `qwen3-14b`, `gpt-oss-20b` and Qwen3 30B A3B 2507 all did worse than `qwen3-8b`, the last saying it had done things it had not. Qwen3.5 35B A3B as GGUF was 300 ms slower to each tool than as MLX, as llama.cpp reuses less of its cache of the prompt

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
- [ ] "Start a recurring alarm for 8 o'clock every day. Then you should start the bedroom lights and call it a wake up alarm" turns the bedroom lights on now as well: the alarm is set with the lights as its command, and then they are turned on. 10 in 10 in `hobo-eval`
- [ ] "Set an alarm for 8 am", then "make it recurring": the model cancels the first alarm and sets a daily one. One daily alarm is what was meant, but `hobo-eval` expects no `cancel_timer` between the two `set_timer` calls, so the case is lost 10 in 10. The case may be too strict rather than the model wrong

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

- [ ] Devices are found when Hobo starts: a Hue bridge or Sonos speaker that comes later, or one away at the start, waits for a restart
- [ ] PS5: wake it from rest, say whether it is on, resting or off
- [ ] Send things to the phone ("send that to my phone")

## Bindles

- [ ] ESP32-S3 bindle on its board (Waveshare ESP32-S3-Audio-Board, ~$17: ESP32-S3R8, 16 MB flash, 8 MB PSRAM, ES8311 codec, ES7210 and two microphones, 7 RGB LEDs, an RTC): the microphone and speaker (ES7210, ES8311), ESP-SR's echo cancelling, in place of the stand-ins (`sound.h`). Its octal PSRAM, which QEMU cannot start, is untried, and so are the wake word's speed with ESP-NN, its false wakes with the board's own microphones, and the stacks with Wi-Fi (its log says what each left unused). So are its lights: GPIO 38 and GRB are from Waveshare's pin table and ESPHome's config, not the schematic, and which way the one going round turns, and how the colours look, are unseen. With certificate dates checked, the clock must be set by SNTP before it connects
- [ ] ESP32-S3 bindle updates over Wi-Fi (OTA): ESP-IDF updates itself from an HTTPS address, and Hobo already serves HTTPS, so it could offer the firmware to the boards itself. The cable only for the first flash
- [ ] ESP32-S3 camera for "what do you see?", bought once the microphone and speaker work on the board. It takes an ESP32 camera on a 24-pin DVP ribbon, through the slot in the case's top. The firmware says `camera` in `hello` and answers `look` with a JPEG under 1000 pixels, so the sensor's quality counts, not its size. The choices:
  - OV2640: 2 MP (1600 × 1200), fixed focus, the cheapest; dull colours, weak in dim light
  - OV5640: 5 MP (2592 × 1944), a back-lit sensor with better colour, exposure and sharpness; runs warmer. Fixed focus or autofocus, which needs code of its own (`0015/ESP32-OV5640-AF`)
  - Likely a fixed-focus OV5640. The standard lens (about 66°) reads a shopping list; a wide one (120–160°) sees the room
- [ ] ESP32-S3 camera: a picture on motion, from a PIR sensor
- [ ] A Bindle wakes whatever runs Hobo from sleep
- [ ] A better "hey hobo": it hears the recorded voice nine times in ten, strangers eight. Retrain with each person's voice, and with TV and music

## System

- [ ] The reply's own words get into what is heard over it ("the remote Arctic island" heard as "No, Arctic Island")
- [ ] A "stop" over a reply is sometimes lost: WebRTC's echo canceller mutes the microphone while the speaker is loud. A plain adaptive filter did better in simulation
- [ ] A command said over a reply without "no", "wait" or "hobo" first is ignored, as it could be the room
- [ ] Tidy the long parts, once a bindle has run on its own hardware for a while, least risky first: the camera out of `Session`, `Assistant._answer`, holding and overhearing out of `Session` as states of their own (a hold now lets itself go, `_watch_hold`), and `Engine.__post_init__` handing the timers, camera and intercom their ways to the bindles. The queue and the words are out of `sonos.py` (`sonos_queue.py`, `sonos_words.py`), the words out of `pipeline.py`, `llm.py` (`heard.py`) and `timers.py` (`timer_words.py`)
