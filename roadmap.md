# Roadmap

What the assistant can do and what is still to come, tracked as a checklist.

Every tool added to the prompt costs the LLM some speed and accuracy, so run
`uv run hobo-eval` when adding one.

## Done

- [x] Wake word "hey hobo": a model of our own that comes with the bindle, trained on synthetic voices and a recording (`tools/train_wake_word.py`)
- [x] End-of-speech detection (Silero VAD)
- [x] Reply spoken sentence by sentence while the rest is still being written
- [x] Action fires before the reply is spoken
- [x] Lights: on/off, brightness, colour, warm/cool, scenes, per room, zone or whole home (Hue and Plejd)
- [x] Lights: say which are on and how bright
- [x] Lights: undo the last change
- [x] Music: play an artist, album, song, playlist or radio station (Spotify through Sonos)
- [x] Music: a genre ("play some jazz") plays a playlist of it, one of Spotify's own if there is one; a playlist of the user's with that name goes first
- [x] Music: pause, resume, skip, previous, volume, shuffle, repeat (the queue or one song)
- [x] Music: say what is playing
- [x] Music: group and ungroup Sonos rooms; a silent room joins the one with music, whichever is named first
- [x] Music: volume, pause and new music in all rooms at once, or in one room "only"
- [x] Music: a long playlist is queued whole, the rest of it while the first tracks play
- [x] Pretend home (`--dry-run`) and model comparison (`hobo-eval`)
- [x] Know the time, date and weekday
- [x] Start a fresh conversation after 3 minutes of quiet
- [x] Remember the current conversation: the last 40 messages
- [x] Follow-up questions: after a reply that asks something, listen for the answer without a new wake word
- [x] Keep listening: after any reply the next command needs no wake word, until nothing is said or `keep_listening_limit` commands have followed each other (`keep_listening`)
- [x] Interrupt: "stop" or "shut up" said over a reply, or while it is working, cuts it off, with no wake word; so does the wake word, and what follows it is the new command
- [x] Echo cancellation on the bindle, so that it hears a person over its own voice
- [x] A turn number in the protocol, so a message left over from an interrupted turn cannot end the next one
- [x] Rude mode: "activate rude mode" / "normal mode"
- [x] Long-term memory: "remember that ..." / "forget ...", kept in `config/memory.json`
- [x] Weather: now, today, tomorrow or the week ahead, at home or in a named place (Open-Meteo)
- [x] News headlines from the feeds under `[news]` in the config
- [x] Wikipedia: look up a person, place, thing or event
- [x] "Tell me more" about a headline or a looked-up page: the article is fetched and summarised
- [x] Calculator
- [x] Replies spoken by the Sonos speaker in the bindle's room in place of the bindle (`speak_in_room` under `[bindle]`, next to `room`), over the music there
- [x] A bindle knows which room it is in (`room` under `[bindle]`): lights, scenes and music asked for with no room named are that room's. "Pause", "next" and the volume are for the music there if it is on, else for the music that is on elsewhere. 106 of 108 in `hobo-eval` with `qwen3-8b`, the 14 new cases among them and the two that fail the same as before
- [x] Timers, alarms and reminders: by length or for a time of day, named or not, listed and cancelled by voice, and kept across a restart (`config/timers.json`)
- [x] Hobo speaks without being asked: a timer that runs out is said, after a chime, by the bindle it was set from, once no command is being heard or answered (no `turn` on those messages in the protocol)
- [x] "Stop" silences a timer being said; the wake word does too, and it is then said once more after the command
- [x] The chime before a timer can be switched off or be a WAV file of one's own (`chime` under `[timers]`)
- [x] The bindle plays the timer's chime as it starts listening, after the wake word, a question or the wake word over a reply, so it is heard to be on (`chime` under `[bindle]`; the sound is in `protocol.sounds` for both sides). The command is sent while it plays and not held back for it: Silero scores the chime 0.03 at most, where 0.5 is speech, and Whisper heard three commands word for word with it under their first words at full loudness and no echo cancelling
- [x] A reply is held when someone begins with "no", "wait" or "hobo" over it, and plays on if it was not for the assistant (`pause_on_speech`; `pause` and `resume` in the protocol). Holding at the first sound of a voice was tried first: music in the room then held every reply
- [x] A command said over a reply without the wake word ("no, turn on the kitchen lights", "Hobo, what's the time") is done without being said again, the reply having been held for it
- [x] Camera: "what do you see?" is answered from a picture the bindle takes when Hobo asks (`look` and `image` in the protocol, `camera` under `[bindle]`), by a vision model of its own (`[vision] model`) so the one that talks stays small
- [x] A look went from 11 s to about 3 s: both models kept loaded, a smaller picture (768 pixels), the picture taken when the exposure has nearly settled, and the vision model's answer spoken as it is written, not reworded by the model that talks
- [x] Something to do later: "turn off the bedroom lights in ten minutes", "play music at nine". Kept as a timer with the command, which is done when it runs out, without a word unless it fails
- [x] A conversation that outgrows the model's context no longer fails every command after it ("Context size has been exceeded"): it is started afresh and the command asked again. Before that, its oldest half is dropped once it takes six tenths of the context, by the model server's count of tokens. At startup Hobo warns if LM Studio has loaded the model with too little context for the prompt and the tools
- [x] Greet by time of day: "hello" at seven is answered "good morning". The part of the day is added to a bare greeting before the model sees it, not to the prompt, where the clock would be read with every command
- [x] Rude mode is a lot ruder: a groan, swearing and an insult or a threat with every reply. It words the reply and nothing else: the command is handled as in normal mode, the reply that comes of it is not said, and the model is asked, in a small request of its own, to word that reply rudely. The groan ("Ugh.", "Christ.", "Oh, for fuck's sake.") is picked and said at once, which covers the wait: the first word comes as soon as in normal mode (0.57 s), the whole reply 0.4 s later. What it calls the user is picked too: left to choose, `qwen3-8b` said "you lazy bastard" every time. The conversation keeps the reply as it was first given, so there is no insult in it to copy and none to forget when rude mode ends. In `hobo-eval --rude` it does the same 78 of 80 as normal mode. No other model was needed: `qwen3-8b` swears when told to, where `qwen3-14b` with the insults in its prompt did 37, saying that things were done without calling a tool. Tried and dropped: the insults in the system prompt (three music commands lost once a speaker was called Living Room, and every rewording that mended one command broke another); the request for the rude wording put at the end of the conversation (read back aloud one time in four); a higher temperature (two commands lost, the same insults); a sigh made of shaped noise where the model wrote `*sigh*` (it did not sound like one)
- [x] The pretend home's third speaker is called Living Room, as the real one now is (both were TV Room), so that `hobo-eval` measures the home there is. A speaker and a room of lights then share a name, which costs a command: 78 of 80 where it was 79
- [x] A reply held before it began, for someone who said "no" or "wait" while Hobo was still working, was never played by a bindle without echo cancelling, and left one that speaks through a Sonos room waiting for ever: neither sends audio once the reply has started, so Hobo did not hear the person finish. A bindle now sends audio while it holds a reply, which makes no sound then, and a reply that turns out to be a Sonos room's is not held
- [x] Whoever a reply is held for has 0.8 s of quiet before they are taken to have finished, where a command has 0.4: a pause after "no, wait" ended it there, "No wait" was heard as "No way", and "way" was answered ("You said 'way.' Could you clarify?")
- [x] `ruff check` holds lines to 100 characters, which it was set to but did not check, and `hobo-eval` has cases for undoing, ungrouping and questions about the home: 87 of 90, in rude mode too
- [x] A dashboard: a web page that shows the bindles and what each is doing, what was last heard and answered with its timings, the timers, the home and the log (`dashboard_port` under `[server]`, 0 for none). Served to Hobo's machine only, and it only shows: nothing can be said or changed through it
- [x] Rude mode ends when asked to, without the model: "rude mode" is heard as "Brood Mode" or "Roadmood", and nothing in the conversation tells the model which mode it is in, so it said it was in normal mode already, or that it had switched and called no tool. While it is on, "normal mode", "stop being rude" or any mode asked to end is taken by Hobo itself
- [x] "What do you see?" asked alone is looked at without leaving it to the model: after a few questions answered with a stock line, it took "what are you seeing?" for small talk and said it had no camera
- [x] A lone "stop" ends the listening with `keep_listening` too: in a room full of sound there was always something to hear next, which was answered, and stopped, and so on
- [x] The next command after a reply is waited for 2.5 s (`keep_listening_s`), where the wake word and a question give 4: the sounds of the room had four seconds to be taken for a command
- [x] `keep_listening` is off as it comes, so only a question is listened on after: in a room full of sound the listening after every reply took noise for the next command
- [x] "Start a timer for three seconds" no longer sets itself again every three seconds: it was kept as the command of a three second timer. A command that is the timer itself is dropped when the timer is set, and nothing can be set for later while a timer's command is carried out
- [x] The model is told when a command it made up for a timer was dropped: "set the timer for three seconds" was answered "I'll turn off the bedroom lights when it goes off", and with that in the conversation every later timer was given the same command and promise
- [x] "No" to a question Hobo asked ends it there, without the model: to "Would you like me to help with something else?" it gave the same reply for every "no", question and all, and so listened on for ever
- [x] `camera = 1` works on a Mac whether or not an iPhone offers itself as a camera: a number no camera has at the moment means the last camera there is
- [x] The dashboard's page is built with React, Tailwind and shadcn/ui (`packages/hobo/dashboard/`, Vite) where it was one hand-written file, with the same things on it. The built page is kept in git (`dashboard_dist/`), so Hobo still runs without Node, at the cost of a build after each change to the page and built files in every such commit. Its script, style and fonts are now files of their own, which the content policy allows from Hobo alone. The route that serves them gave out any file beside them at first (`/assets/..%2fdashboard.py`: a `%2f` is a slash again by the time the name is looked up), and now only files of `assets`
- [x] The dashboard opens a turn's tools: what each was asked, what it answered (the first 2000 characters) and how long it ran, and the reply as it was first worded where rude mode said it otherwise
- [x] The dashboard charts the time to the first spoken word of the last turns, split into hearing the command and the rest, with the typical turn drawn across. Recharts, through shadcn's chart, more than doubled the page's script (290 to 660 kB), which a page served from the same machine can bear
- [x] The dashboard shows how full each bindle's conversation is: the tokens the last turn took of the model's context, with a mark at the part past which the oldest half is dropped (by messages where the context is not known), and whether rude mode is on
- [x] The dashboard shows the home room by room: each light on or off with its brightness, and what the room's speaker plays, how loud and with which other rooms. The speakers are asked in the background every five seconds while a page is open; the lights cost nothing. Seen with the pretend home only so far, whose lights are always on at 60
- [x] Music started in a room the user names plays there alone: the room leaves the rooms it played together with, which play on. It took "only" for that before, and "play Metallica in the kitchen and Pink Floyd in the bedroom", with every room playing together, played Metallica and then Pink Floyd in all three. With no room said, the music is changed in all the rooms that play with the user's, as before. "Stop the music in the living room" stopped all three the same way: one room of a group is stopped by leaving it, as in the Sonos app, and the others play on (handed to another room by Sonos if the one left led them). Asked to play again, the room goes back to them, as alone it has nothing to play
- [x] The dashboard shows what plays in a panel of its own, once for each set of rooms that play it together: the title, who it is by beneath it, and the rooms. In the room it was one long line ("Experience by Ludovico Einaudi · with Bedroom, Living Room") among the lights' short ones, and hard to read. A room, opened, lists its lights and speaker each by an icon, cyan while on, with the speaker by its name and its volume in per cent like a light's brightness
- [x] The dashboard's log can be narrowed to warnings or errors and to the lines that hold every word typed in its box. In the page alone: Hobo still sends its last 200 lines
- [x] The dashboard's last turns outlive a restart: each is added to `config/turns.jsonl`, which is written anew with the last 50 when it holds a hundred. Not for a pretend home, and not without a dashboard. The list of turns is kept to a screen's height, so the log below it stays within reach
- [x] The dashboard is sent what changes, when it changes, over a stream it keeps open (server-sent events at `/events`), where it asked for everything every second and was sent the whole log each time. Hobo looks four times a second for something new to send, so a bindle that starts to listen shows at once. `/state` still answers with everything, for a look from a terminal
- [x] The dashboard opens a bindle's conversation as the model is given it: the system prompt, what was heard, each tool call with its arguments and answer, and what Hobo said. Asked for when it is opened and again when a message is added, not sent with everything else
- [x] A quieter dashboard: black and white with cyan for what is alive or lit, where it had green, blue and orange. The time to the first word is an area chart across the top with the typical, latest and slowest turn in figures. A turn is two lines, its time and a bar of where the time went (taken out at first, and missed), and opens to its timings in figures and its tools; a room is one line, and opens to its lights. The tools have a panel of their own, and the home as the model is told it is no longer shown: the rooms say the same, and `/state` still has it. The time to the first word is a white line, with hearing the command and the time from there as lines of their own under it, in blue and cyan: two tones of cyan alone could not be told apart surely enough, and stacked, the whole was only the upper one's edge and looked like a line missing. The top bar names each thing it says (model, context, sees with, up) where it ran them together with dots
- [x] "Stop the music" or "cancel my alarm" said over a reply, or after the wake word said over one, is that whole command: the model was asked "the music" and "the timer", as a leading "stop" or "cancel" was cut off as the interruption. Only one said apart ("stop, what's the weather?", which Whisper writes with a comma) is cut off now
- [x] A reply held for someone talking over it no longer leaves the bindle or Hobo waiting for ever when the turn ends without a `resume`: an `idle` (a turn that failed while held) or listening on ends the hold on the bindle, as the protocol says, and on Hobo's side every `idle` does. A `pause` that reaches a bindle after it has played the reply out is let pass there, and Hobo takes a bindle that sends no audio for 2 s as holding nothing. Before, nothing was said unasked on that bindle until its next wake word, and with timers rung one at a time no timer anywhere
- [x] One Sonos speaker that does not answer (unplugged, asleep, off the network) no longer fails "pause", "next", the volume and "what's playing" in every room: it is left out, and said to be not answering
- [x] "Tomorrow" and the part of the day are taken from near the time that was said: "remind me at 9 to plan tomorrow's meeting" was set for the next day, "Good night, wake me up at 7" for 19:00, and "what's the weather tonight? ... wake me at 7", which reaches the timer as one, for the evening. After midnight "wake me at 7 tomorrow" is the morning ahead, not thirty hours away
- [x] Timers ring side by side: saying one waits until its bindle is free, and one bindle in a long conversation held up every other bindle's timers, and those set to do something. A failed write of `config/timers.json` no longer ends the loop that rings them: they ring on, and only a restart loses what changed
- [x] "Everywhere" is where the music goes only when it is said of the music: "turn on the lights everywhere and play jazz in the kitchen" played jazz in every room. A part of the command about the lights is not looked in, and a room the user names for the music is the one meant. Music that is not found leaves the rooms as they were, where they had been grouped for it first
- [x] A "No." over a reply that says "now" or "not" stops it: Hobo told its own voice in the microphone by letters, and took the "no" for its own
- [x] A turn cut off by "stop" or a new wake word stops the tools it had started, and the conversation keeps each call with what came of it ("stopped part-way" for one still at work). A tool went on after the turn had ended, and the whole round of calls was dropped from the conversation, so "no, the kitchen" had nothing to correct
- [x] A playlist that is not the user's is looked for on all of Spotify: asked for as a playlist, one by Spotify or anyone else was never found, and a song or an album of the name played in its place
- [x] A light change that one system makes and the other fails (Hue and Plejd lights in one room) is said to be partly done, and "undo" puts back what did change: it was said to have failed, and left out of undo
- [x] `config/turns.jsonl` stays short across restarts: it was written anew only once one run of Hobo had added a hundred turns, so restarts that each added fewer let it grow for ever. Only its owner can read it, as with the other files Hobo keeps
- [x] "Not now" to a question Hobo asked ends it, as "no" does: its "now" was dropped first as a polite word, and the rest went to the model as an answer
- [x] A bindle without an `id` goes by its machine's name, where every one was "mac", and `config.toml` no longer sets it: two bindles of one name are one to Hobo, which asked whichever had connected last for a picture and said the other's timers there. Hobo warns when a bindle connects under a name that is connected already
- [x] Checks that could not fail now can. The dashboard's test that nothing is put in as HTML looked for `innerHTML`, which React's `dangerouslySetInnerHTML` does not contain. `npm run typecheck` checked no file, as the root `tsconfig.json` lists none and only refers to the others (`tsc -b` now). `hobo-eval` counted a tool call that was refused as done: the pretend home noted it before the tool ran. The test of waiting for the speaker to fall quiet before speaking unasked passed with no waiting at all: it timed the end, which comes the reply's length after the start however soon that was. The bindle tests' speaker drained unlike the real one; both now meet the same tests. Hue and the echo canceller have tests of their own
- [x] The echo canceller's reference, the reply as played, is resampled to 16 kHz as one stream: each 10 ms piece of it was resampled apart, with a jump at every edge, and a 24 kHz voice's echo was taken out by 28 dB where it now is by 44
- [x] A timer set by its length is that long when the clocks change while it runs: the length was added to the time on the clock, and two hours from 01:30 on the night the clocks go back rang an hour late. A timer that runs out while the machine sleeps rings within a second of its waking, where it rang as long after as the machine had slept: the wait was counted on a clock that stands still in sleep
- [x] The dashboard says Hobo does not answer once its stream has been silent for 25 seconds, and connects again: a Hobo that hung, or a connection lost while the machine slept, left the page saying "live" over what it had last been sent. A part of the page that fails on what it was sent says so in its place, where one turn of an unexpected shape left the page blank
- [x] A bindle with the wrong token stops and says why, where it tried again every two seconds for ever, with a warning each time
- [x] A command may be `max_seconds` (15) long from its first word: they were counted from the wake word, so one begun after a pause had less
- [x] A batch of a long playlist that the speaker refuses while the rest is queued is tried again (after 10 s, a minute, three minutes), and only then given up on, in one line of the log: a Sonos Amp leading three rooms refused one (UPnP 800, "not a coordinator") twelve minutes into a 4000-track playlist, with nothing changed that Hobo knew of, and the rest went unqueued with a traceback. Why it refused is not known; the same playlist queued whole after a restart. A speaker that now plays along with another room (grouped in the Sonos app) is no longer playing its own queue: the queueing stops there, as it does when Hobo groups it

## Talking

- [ ] Makevoice brittish female?
- [ ] "Stop" over a reply spoken by a Sonos room: only the wake word interrupts one, as the room's sound cannot be taken out of the microphone's
- [ ] Replies in a Sonos room whose speaker cannot play clips (S1): pause the music, speak, put it back
- [ ] Replies that stay short in a long conversation: after a while each one ends with an offer ("Let me know if you'd like to adjust the volume"), which invites a "yes" that means nothing
- [ ] Music or talk in the room heard as "Yes." after a reply is answered as a command while it keeps listening (`keep_listening`): "yes" is not among the fillers it ignores

- [ ] A timer that rings until it is stopped: it is said once, which someone out of the room misses
- [ ] Reminders further ahead than tomorrow ("on Friday", "on the 3rd"): a time of day is the next time the clock shows it, or tomorrow if that is said
- [ ] "In ten seconds, turn on the lights" is done at once: `qwen3-8b` puts off minutes and times of day, not seconds. Rewording the tool to fix it made "wake me at 7" into a command
- [ ] Announcements from one bindle to another ("tell the kitchen dinner is ready"), over the same unasked speech
- [ ] Unknown rooms: with the talking tools added, "turn on the lights in the garage" is answered "already on" without a tool call (a prompt line fixes it but costs two music commands in `hobo-eval`; try a larger model)
- [ ] Remember things without being asked
- [ ] Something to do and something to answer in one breath: "turn on the kitchen lights and tell me the weather" turns the lights on and only promises the weather (two rewordings of the prompt each cost a music command; the case is in `hobo-eval`, where the larger models tried score lower overall). The three timer tools cost the other such case, "turn off the bedroom lights and what's in the news", which passed before them
- [ ] "Dim the living room to 20 percent and pause the music" pauses the speaker in the living room, which is not the one playing: the kitchen plays on and the music is said to be paused. The room named for the lights is taken for the music too (the case is in `hobo-eval`). When the speaker was called TV Room the room was left out
- [ ] A sigh for rude mode that sounds like one: a recording, a WAV file as for the chime
- [ ] In rude mode the command after a long reply (the news) is sometimes slow to its tool call, 0.9 to 1.5 s where 0.4 is usual. Not looked into: the request for the rude wording may cost the model server part of what it had cached of the conversation
- [ ] A named timer set in the middle of a conversation is sometimes given something to do that nobody asked for ("set a pasta timer for 8 minutes" after a command about the kitchen lights: `command: "turn on the kitchen lights"`), and then does that without a word in place of ringing. In normal mode too; not in `hobo-eval`, where each command begins a conversation

## Music

- [ ] "Repeat this song" is answered with "which song?" by `qwen3-8b`, where "put this song on repeat" and "loop this song" repeat it. Naming the phrase in the tool's description fixed it and made "go back to the previous track" name a room nobody said (the case is in `hobo-eval`)
- [ ] The same music named for two rooms in one breath ("jazz in the kitchen and the living room") plays in each on its own, out of step, as two calls of the tool: the second could join the first. Where the two played together, they did so before, when a named room kept its group
- [ ] Pick music for a mood or occasion ("something calm for dinner"). A genre from the list in `tools/sonos.py` (`GENRES`) plays a playlist whatever the model makes of it; anything else does only when the model sends `kind="genre"`, which nothing in the prompt teaches it. An example in the tool's description ("'some jazz' is name='jazz', kind='genre'") made `qwen3-8b` call "radio swiss jazz" a genre and name a room for "go back to the previous track": 90 of 94 in `hobo-eval`, 92 without it
- [ ] Move playback from one room or device to another


## Information

- [ ] Web search (facts come from Wikipedia for now, which answers a name better than a question)
- [ ] Read an article from a link sent from outside, such as the phone
- [ ] Avanza tool

## Devices

- [ ] PS5: wake from rest mode, say whether it is on, resting or off
- [ ] TV follows the PS5 (this should probably work out of the box, the tv starts when the ps5 is started)
- [ ] Keep the vision model loaded beside the one that talks without a hand: LM Studio unloads one to load the other, and a look took 11 s. `lms load qwen/qwen3.5-9b` keeps it, but only until LM Studio restarts. One model for both is the other way, but `qwen3.5-9b` scored 68/74 against 72/74 and was three times slower to a tool call
- [ ] A look still takes about 3 s: 1.3 s of it is the camera opening and finding its exposure (2.5 s in a dim room), 0.8 s the vision model reading the picture. Warming the camera at the wake word would save most of the first, at the price of its light coming on with every command
- [ ] A reply the vision model gives is in its own words: rude mode does not colour it
- [ ] Choose the bindle's camera by name: by number, the Mac's own is 1 while an iPhone offers itself as a camera and 0 when it does not. A number no camera has now means the last one there is, which covers the Mac's own and no other choice
- [ ] A picture nobody asked for (motion, a doorbell): Hobo logs it and does nothing
- [ ] Phone: send things to the phone ("send that to my phone")
- [-] Controll the Ring camera? - NOPE NO GO!

## System

- [ ] Words of the reply itself get into what is heard over it: "No, Arctic Island. No, wait, tell me about the kitchen" where the reply was saying "the remote Arctic island". The reply was held, played on and held again within two seconds, and the model made sense of the command all the same. Only what is the reply's words and nothing else is taken for the assistant's own voice
- [ ] One "stop" over a reply is sometimes lost and has to be said twice: WebRTC's echo canceller mutes the microphone while the speaker is loud. A plain adaptive filter did better in simulation
- [ ] A command said over a reply with nothing before it ("turn on the kitchen lights"): only "stop", or one that begins "no", "wait" or "hobo", is taken as meant for the assistant; anything else could be talk in the room or the music

- [ ] A better "hey hobo": it hears the one recorded voice nine times in ten, strangers eight in ten. Retrain with a recording from each person who will talk to it, and with TV and music among what it must stay quiet through (`models/hey_hobo.retrain-poc.onnx` is a first retraining, no better than the one in use)
- [ ] Hobo on the PC
- [ ] Load the model with enough context without a hand: LM Studio gives it 4096 tokens unless told otherwise, and `lms load qwen/qwen3-8b --context-length 16384` lasts only until LM Studio restarts. Hobo warns at startup, and cuts the conversation back to what there is
- [ ] Follow a context length changed in LM Studio without a restart of Hobo: it is asked for once, at startup
- [ ] Raspberry Pi bindle
- [ ] ESP32-S3 bindle: a dedicated voice puck instead of a Pi or a spare computer (Waveshare ESP32-S3-Audio-Board, ~$17: ES7210 mic ADC + ES8311 DAC, 8 MB PSRAM, 2.4 GHz Wi-Fi, speaker header sold without the speaker, DVP camera connector). Not the Python bindle running on the board: the firmware is a second client of the protocol, in C on ESP-IDF, reimplementing `client.py`'s state machine. The protocol (JSON + 16 kHz PCM) and Hobo do not change, so the Python bindle stays as the reference and test bench (`--wav-in`/`--wav-out`, `test_bindle_with_hobo.py`). Two parts do not port: the wake word must be retrained for microWakeWord/ESP-SR (`hey_hobo.onnx` cannot run on the chip), and echo cancellation moves to ESP-SR using the ES7210 reference channel (the board is built for this, but expect tuning)
- [ ] ESP32-S3 bindle camera: snapshot on motion into the `image` message (pairs with "what do you see?" above and "Door camera greeting" below). Add a PIR sensor (~$2) and keep the camera asleep until it fires, rather than frame-diffing video, so motion sensing does not compete with the always-on voice loop; needs a separate OV2640/OV5640 module, and continuous video alongside the voice loop is a stretch on one S3
- [ ] Tidy the long parts, once a bindle has run on its own hardware for a while and the fixes that brings have slowed down. Not before: what goes wrong on the device must be the device's doing and not a refactor's, and those fixes will land in the very code that would be moved. In the order of least risk: the half of `sonos.py` that plays music (finding it, the queue, links, stations) into a module of its own, with the locks and tickets of the queue kept in one place; the camera (`look`, `on_image`) out of `Session`; `Assistant._answer` into one round of streaming and the settling of its tools, with `hobo-eval` run after, as `_cut_short` relies on when each message joins the history; the holding and overhearing out of `Session`, whose flags are written by several tasks in an order that matters; and `_say_unasked` with the `speak` of a reply, which differ in small ways (no turn number, a chime, waiting until it has played, no letting go of a hold for a Sonos room) that each have to be decided. The last two need a bindle and a Sonos room to listen to
- [ ] The Pi wakes the PC/Mac whatever runs Hobo from sleep
- [ ] Door camera greeting
