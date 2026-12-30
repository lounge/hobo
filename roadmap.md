# Roadmap

Done, tried and dropped, and still to come. Each tool or prompt change costs speed and
accuracy: run `uv run hobo-eval`. Scores move by a command from run to run; the last full run
was 150 of 150 with Qwen3.5 35B A3B (MLX), once a timer, alarm or reminder could be renamed
(Done, Timers). The runs before lost one or two, each another.

## Done

### Listening and talking

- Wake word "hey hobo", our own model, shipped with the bindle (openWakeWord; microWakeWord to compare)
- End of speech by Silero VAD; a command may be 15 s from its first word
- Reply spoken sentence by sentence as it is written; the action fires before the reply
- A chime as listening starts; the command may be said over it, which neither Silero nor Whisper minds
- Follow-up questions answered without the wake word; "no", "not now" or "nothing else" ends them without the model
- `keep_listening` (off by default): no wake word after any reply, up to `keep_listening_limit` in a row. A lone "yes", as music and talk are heard, is no command; to a question it is the answer
- Interrupt with "stop" or the wake word, over a reply or while working; "stop the music" over a reply is that whole command
- `pause_on_speech`: a reply held on "no", "wait", "hobo" or a "stop" that may go on ("stop the music") over it, played on if it was not for Hobo; a command said over it is done without repeating it
- What is said over a reply is cut at its words, not its spaces: "no, make it 7:30" or "stop, play AC/DC" broke the turn, or left the reply held for good
- What follows a "no", a "wait" or a "never mind" over a reply is a command only when said apart from it ("no, the kitchen"): run into it ("no problem", "no rush", "wait for me") it is said to the room. A list of such phrases had grown by one at each misfire. The cases are one table (`test_heard.py`)
- "No way", "no problem", "no worries" and the like, said to someone else over a held reply, play it on; "wait a minute" holds it as "wait" does. Both were carried as commands ("way!", "a minute.")
- Hobo's own voice, heard over a reply, is what the speaker was saying then (`Speaker.playing`), not the whole reply sent 20 s ahead: a "No." was dropped whenever a "no" was still to come in it
- The reply's own words in what is heard over it are taken out first (`own_voice`, `past_own`): "the remote Arctic island", heard as "No, Arctic island.", cut the reply off and was asked as a command, and heard before what the person said ("Remote Arctic island. No, the kitchen.") they kept it from cutting in at all. After a "stop" or "hobo" they are no command
- What is said unasked waits, after a reply that listens on, for the bindle's `wake`, and the wake word counts it as heard only once it began to play: a "no" to the reply's question ended a timer nobody had heard
- Each bindle says how far its speaker has come (`played`, each half second and once played out), so Hobo need not reckon it from when it sent the speech: what is said unasked waits until the bindle has played out, the wake word counts it heard only once it said it was playing it, and it is said again (twice at most) when it was never said to have played, as on a connection gone dead unseen. Older boards are still reckoned for
- An `idle` that came as a held reply played out left it held for good, in both bindles
- Echo cancelling on the bindle (44 dB, its reference resampled as one stream)
- Turn numbers in the protocol, so an interrupted turn's leftovers are dropped
- Conversation: the last 40 messages, fresh after 3 minutes of quiet, oldest half dropped near the context limit
- A command said again is done again: its earlier exchange is left out, or the model repeated its first reply and did nothing
- Messages to another room ("tell the kitchen ...", "tell everyone ..."), said there after the chime once nobody is talking to it, with the room they are from; the asker answered at once. No command lost in `hobo-eval`, no slower
- Long-term memory: "remember that ..." / "forget ..."
- Greeting by time of day
- A British voice, `bf_emma`, which says its words the British way (as do the other `b` voices)
- Times of day said in words, as `[timers] clock` has them ("nine o'clock", "eighteen thirty", "twenty-one oh five"; "six thirty PM" on the 12-hour clock), for the voice alone (`tts.spoken`): it read the figures one by one ("nine zero zero"), and the model, told to say a time as written, still wrote "9:00 AM"
- A bindle's `room`: lights, scenes and music with no room named are for there. Hobo's `[rooms]` sets it by id, read at each connection: a board moved needs no flashing nor restart
- A bindle goes by its machine's name; a wrong token stops it with a message
- Encrypted beyond its machine: `wss://` and HTTPS, under Hobo's own authority, which vouches for home names only
- The reply is all that was said, not the model's last round alone: what was said before a tool was called ("Let me check the kitchen.") was missing from the Telegram chat's answer, the dashboard and `turns.jsonl`
- A closing offer ("Let me know if you need anything else.") is neither said nor kept in the conversation (`without_offer`): in a long one every reply came to end with one, inviting a "yes" that means nothing

### Home

- Lights (Hue and Plejd): on/off, brightness, colour, warmth, scenes, by room, zone or home; which are on; undo; "partly done" when one system fails, or some of one system's lights, and undo puts back what changed
- Music (Spotify on Sonos): artist, album, song, playlist, radio or genre; pause, skip, volume, shuffle, repeat; what's playing. "Free Bird by Lynyrd Skynyrd" is that artist's; "playlist" passed in a name is left out
- Sonos rooms: group and ungroup; music in a named room plays there alone; long playlists queued in the background with retries; a speaker that does not answer is left out, also for the favourites and on the dashboard; the TV or a line-in on a speaker, which Sonos gives no title, is named so on the dashboard and in "what's playing"
- A room named only for the lights is not the music's ("dim the living room and pause the music")
- The same music in several rooms in one breath plays in step: the rooms after the first join it
- A room leading others that play: Spotify's first tracks are fetched while it leaves them, as Sonos takes 1 to 10 s to hand over
- Move the music: it plays on in the new room, which joins first so it is never silent, and stops in every room it played in, or the one named. The answer waits for a leader to hand over (10.3 s measured). The model left the old room playing, or took the new one out
- Plejd's connection, gone without a word when Bluetooth is reset under it over a sleep, is let go of once a ping goes unanswered for 10 s, and made again when the lights are back in range; a command waits 15 s at most for the mesh, and is refused at once while the keep-alive finds them out of reach, as Hue's are. bleak on macOS waited for ever: the lights showed as last reported, a command for them hung the turn, and nothing connected again until Hobo restarted. Out of reach and back are each logged once, not every minute
- Hue and Sonos come back on their own: a bridge away at startup or lost later is connected to again every 30 s, by mDNS where it has moved, and its lights are refused at once while it is away, as Plejd's are; the speakers are looked for every 5 minutes, and for a room asked for with none known. The model's tools and the home's description follow, changed only when what is there has. With Hue paired, Hobo starts while the bridge is away
- After the home changes (a system or a room comes or goes), each connected bindle's prompt is read into the model server's cache anew, one at a time and only while none is spoken to (`Engine.warm_anew`): its next command read it all again, more than its warm-up at the wake word covers
- A Sonos speaker given a new address is found there by the command it failed: a speaker that does not answer has the speakers looked for (at most every 30 s, as for a room nobody knows), and the command is done again if they have changed. It failed every command until the next look, up to 5 minutes. A room stopped alone rejoins the others by their uids, where they are now: one of them at a new address failed the "play" that put it back. Tried with stand-ins only
- A Hue bridge that says no (Hobo's key not taken, too busy, its own error, an HTTP status) is said so to the model, as final, with why: it was a tool that broke, to be tried again, with a traceback in the log
- From the code review of 22 December 2026: music asked for again in another turn plays (`_together` goes by the turn, B6); "what's playing?" says every room unless one was named (B17); Plejd out of reach and back, and a calendar that failed and was then read, are said so on the dashboard and then no longer (`Home.note`, B16); closing Plejd no longer waits for ever on a link gone silent (B15)

### Timers

- Timers, alarms and reminders: by length or time of day, named, recurring on chosen days, listed, cancelled by name, time or days, kept across restarts
- A call to `set_timer` is read into what was asked for (`Asked`: kind, time or length, days, name, reminder, command) from the words and the call alone, before anything is set (`read_call`), with a table of cases (`ASKED`)
- Before 5 am "tomorrow" is the day about to begin for the calendar and the weather too, as it was for alarms: one module reads the day said (`day_words.py`), where three had each a rule of their own
- Commands for later ("turn off the lights in ten minutes"), and alarms that do something as they ring
- Timers and alarms ring until "stop" (or `ring_times`), reminders chime; each sound can be your own WAV
- Said on the bindle they were set from, once it is free, alongside other bindles' timers
- After the first alarm of a morning, the day's events and the weather, from an assistant of its own asked for what the home has (`Timers._good_morning`, `the_day_asked`); once a morning, whichever alarm it follows; `[timers] morning_summary`. Asked for plainly ("what's my day like?", "the morning summary", "... tomorrow"), the model is asked the same (`asks_about_the_day`): asked to "run the morning summary", it told the time, the weather and the news, and nothing of the calendar
- Right across clock changes and a sleeping Mac
- The model's odd calls taken as meant (`at: Sunday`, 19 hours for "at seven"); commands it made up dropped, and it is told
- A 24-hour clock (`[timers] clock`): "wake me at 7" said at noon is the morning
- What was said, where the model passes on less: "cancel the 8 o'clock alarm" passed as "alarm" with two set, a reminder passed as a timer's name, days in an alarm's name ("weekend alarm")
- A timer's name loses the word "timer" (no "Kitchen timer timer"); the dashboard shows named timers and reminders by name alone
- A named timer with something to do rings and does it: it was a command, done without a sound
- "Cancel all timers" leaves alarms and reminders, and cancels nothing with no timer set; "every day" in what was said is an alarm that rings each day, not every one
- "12 tonight" and "12 midnight" are 00:00, also when the model passes "00:00" (both were noon). A one-off on another day is listed with its day and cancelled by it; one set where a recurring alarm already rings is not set twice; none is named after its own time ("For 12 midnight")
- A request said after a reminder is its own: the lights, an alarm and a pasta timer were taken for more reminders (`reminded_of`). A reminder with something to do chimes, says it and does it: its command was dropped, or the reminder never said
- A repeating alarm the clocks skip (02:30 as they go forward) rings at 03:00 that night, as they skip it, and at 02:30 after (`Timer.at`, `instant`): it stayed at 03:30, and could replace one set for 03:30; and it rang at 03:30 that night, as Python reads a time that is not there by the hour before
- An alarm cancelled from another room, or replaced, as it rings falls quiet within half a second (`wanted`, asked as it is said; `stop`): it rang on for up to `alarm_minutes`
- "In ten seconds, turn on the lights" is put off, with Qwen3.5 35B: an earlier model did it at once. A case in `hobo-eval`
- "Set an alarm for 7 and turn on the bedroom lights" is the lights now, and an alarm that does nothing more: the model turned them on now and put them on the alarm too (`done_now`; "it should", "then", "to turn on" leave them the alarm's). Nor is the alarm named after what it does and when ("for 7 and turn on the lights alarm"), as it came again for "Set an alarm for 7 o'clock. It should turn on the bedroom lights"
- What is tied to an alarm's ringing is not done now as well: "Start a recurring alarm for 8 o'clock every day. Then you should start the bedroom lights and call it a wake up alarm" came with the lights on the alarm and turned on now too, 10 in 10 in `hobo-eval`. By the words (`done_as_it_rings`), a call that acts (`Tool.acts`) is then not made, and the model is told to give it to the alarm if it has not
- "A new alarm" is not named "new": "set a new alarm for seven tomorrow" rang as the "new for seven tomorrow alarm", and "cancel the new for seven alarm", heard as "new 4-7", found none
- One day of a recurring alarm skipped ("no alarm tomorrow", "skip Friday's alarm"), and the alarm kept for its other days (`Timer.skip`); of several, the one that rings that day. "No alarm tomorrow" came as `cancel_timer` of "all", and the weekday alarm went for good: the model's "all" now counts only when the user said it (`ALL_SAID`). Two cases in `hobo-eval`
- An alarm renamed or given something to do is the same alarm, on its days, with the days it skips: the model cancelled it and set it anew, and it was set once, as not said to come back (an alarm cancelled in the turn counts as the one set again, `Timers._cancelled`); "call it go to school", with nothing said of what it is, was a timer set beside it; a name the model made of what it does ("at 7 on with bedroom lights") is not taken (`name_said`). "No, the alarm should turn on the bedroom lights" ties them to its ringing (`TIED`): with the command it answered, they were for now. Two cases in `hobo-eval`
- Renaming one ("rename the go to school alarm to go to bed", "go to school should be named go to bed"), by a tool of its own (`rename_timer`), to a name the user said: the model said it could not rename an alarm, and then that "go to bed" made no sense as one. Told in `set_timer` to rename by setting again instead, it did so in the eval's two-turn cases but not in a fresh conversation, where it refused or cancelled the alarm and set it with no time, which lost it: one cancelled in the turn and set with no time is set at its own time and days. The tool took "make it recurring" for a rename, so `set_timer` says it is set again for its days, and "recurring" with no day said is every day (the model passed weekdays). 150 of 150 in `hobo-eval`, the median first tool call 0.50 s to 0.56 s
- Changing one that is set (`change_timer`, in place of `rename_timer`): its time, days, what it does or its name, from any room or the Telegram chat, and it still rings where it was set. The model renamed for every change ("change the 7 o'clock alarm to 8" left it at 7, called "8 o'clock alarm"), or set a second one from another room. Lists and "which one?" name the rooms once there are timers in more than one, and "the bedroom alarm" is found by its room, to cancel too. "On weekends too" adds the days. 157 of 157 in `hobo-eval`
- An alarm the clocks skip is listed and cancelled by the time it was set for (`Timer.clock`, B13); "the workday alarm" and "the weekday alarm" are the one on weekdays (B18); while a timer's command asks the model, Hobo is not idle, and LM Studio does not reload the model under it (B22); `hobo-eval` notes no timer for a call that set none, and a case the model fails to answer fails alone (B23)

### Information

- Time and date on the 24-hour clock (a model moved it to 12), weather (Open-Meteo), news headlines, Wikipedia, "tell me more", calculator
- Wikipedia's answer that it could not answer was taken for nothing found ("look up Africa", found twenty minutes before): it is asked once more a second later, and if it still cannot, that is said. What it sent when nothing is found goes to the log

### iCloud

- The calendar over CalDAV, with an app-specific password: "what's on tomorrow", "when is the dentist", "add lunch with Anna on Friday at 12" (all day without a time), said back with its date. Times and titles for a day; place and notes only for an event asked about by name
- The day settled by Hobo ("Friday", "the 3rd", "next week"), over a date the model made up from the year it learnt in
- "Last Friday", "last week" and "last weekend" are the days gone, not the coming ones, nor moved into next year
- "The 30th" in a month that has none is the next there is, and 29 February the next leap year's: refused, and a leap day moved a year raised
- With iCloud away the coming week is tried after 30 s, doubling to five minutes: it was every 15 s after midnight. The password goes over HTTPS alone: a redirect, or an address in an answer, to `http://` had it sent there
- A CalDAV client of its own on `requests`: the `caldav` package brought urllib3-future, which replaces urllib3 for every package at each start
- The coming week kept, read every five minutes and just after an event is added: asked about at once, and shown on the dashboard, place and notes when pointed at. Timers, Playing and Calendar show only while they have something
- "What's next on my calendar" was told today had nothing, with an event on Sunday: days with nothing still to come are followed by the first day after with something, in the coming 90 days
- `hobo-icloud-setup` tries the password before keeping it. While the phone was sent to through Messages, it had macOS ask for Messages then, not at the first command, and asked for the phone's number: sent to the Apple ID Messages was signed in to, the same text came from one of its addresses or the other, into two threads on the phone
- "Send that to my phone", to the user alone, of the reply before (`answered`; with the page's address after a look-up or an article) or what was said. It was an iMessage through Messages on the Mac, to `[icloud] phone`; it is now the Telegram bot's (below)
- A plain "send that to my phone" is sent by Hobo (`asks_to_send`), and the model only says what came of it, in 0.2 s, not 0.8: first in a conversation, "Sent to my iPhone" was answered "I've sent the message", with nothing called. `hobo-eval` holds that case to its reply (`Reply`)
- "Look up Africa and send it to my phone", with both called at once, sent the reply before: an empty text is refused once another tool was called that turn (`called`), and the model sends what was found
- "Take a picture and send it to my phone" was answered by the camera's model, given the whole sentence, that it could not. It is told the sending is done for it, and the picture goes, as with "send that" after "what do you see". Messages sent it from `~/Pictures`, where it sends a file from a script; the bot uploads it as it is
- In `hobo-eval`, 12 cases more, none lost, about as fast (482 ms to the tool call, 661 a turn, against 475 and 642). A hint in `look`'s description to call `send_to_phone` too cost 20 ms a command and was not needed; one example more in `send_to_phone`'s, 20 more
- An event added again after an add that took too long is added once: the same uid for ten minutes, and iCloud's 412 for one there already (B14). "At 3 maybe" and "4 marching band" are no dates: a month is its whole name or its short form (B10). `hobo-icloud-setup` stopped half way keeps what was saved before (B28)

### Telegram

- A bot of Hobo's own (`telegram.py`): write to Hobo from the phone and get the reply there, a conversation of its own. By long polling, so no port is opened at home. It answers one Telegram id alone (`[telegram] user`); anyone else gets no answer and is logged once. Text, and pictures: one sent is looked at with its caption as the question (`shown`), and a question with it looks without the model deciding, as a plain "what do you see" does. It was "I can only read text for now". The last picture sent is kept in memory for an hour, for "what was in the photo I sent?" from any bindle (`asks_about_sent`, `Vision.keep_sent`). A message that came while Hobo was away for over a minute is not done, and it says so. Retried after a failure, said once; a refused token stops it, saying what to do. Its turns count for `Engine.idle`, so the model is not reloaded under one
- "Send that to my phone" goes through the bot (`tools/phone.py`), pictures too, uploaded as they are, on any machine. The tool's name and description are as they were, so `hobo-eval`'s cases hold
- "Take a picture and send it to me" is done by Hobo, a look and then the send, with what was seen as the picture's caption (`asks_for_a_picture`). The model called `look` alone, which ends the turn; or `send_to_phone` alone, which sent the picture before, the user's own photo from the phone; and after a few looks at that photo it said it had no camera, again each time. In two steps ("take a picture", then "send it to me") it worked. A new picture asked for is never one from before, and a photo sent from the phone is not the camera's to send
- The chat's turns on the dashboard, as a bindle's are: in the Turns panel and `turns.jsonl`, with their tools and timings (from the message's coming to the reply sent; left out of the chart of time to the first spoken word), and the chat beside the bindles, with its conversation and what keeps it from Telegram (`Engine.chat`). They were in the log alone. Both kinds are made by one function (`turns.kept_turn`)
- Voice messages: heard by the bindles' Whisper (`Engine.transcribe`), in its turn beside them, and answered in Hobo's voice (`Engine.synthesize`, sentence by sentence), as a voice message with what was heard and the reply as its caption, so a mishearing is seen. Telegram's Ogg Opus is read and made by PyAV, which faster-whisper brings with FFmpeg's libraries in it (`opus.py`): no program to install. faster-whisper's own `decode_audio` passes PyAV 19 an argument it no longer takes. One over a minute long is not heard. Kokoro, the encoding and Whisper add about a third of a second to a short command
- `hobo-telegram-setup` tries the token, finds the user from their pressing Start and asks whether it is them, sends a message to show it works, and takes out the old `[icloud] phone`. An `[icloud] phone` left in `secrets.toml` is warned of and passed over, not refused, so Hobo still starts after the update. The token is kept out of what is logged of a failure
- A picture or a voice message Telegram refuses sends the reply as text (B7); a Telegram that does not answer is said to give no answer, not "()" (B21). The picture a turn took goes with that turn's reply (`Answer.number`)

### Camera

- "What do you see?": a picture from the bindle's camera, in about 3 s (was 11); a plain "what do you see?" looks without the model deciding
- The model that talks also looks: it read a whole shopping list where `qwen3.5-9b` read half, and begins in 0.3 s, not 0.9
- Another room's camera, named in what was said ("what do you see in the bedroom", "take a picture from the bedrrom camera" typed): from any bindle, and from the Telegram chat, which has none of its own, the one camera there is. Read from the words, not the model's (`heard.rooms_to_look_in`), so the tool is as it was. Asked from the chat, the picture comes back with what was seen. It was "the bindle is not connected", and the model offered to check the other devices
- A room with a number ("bedroom 1", "bedroom one") is looked in through its own camera: the digits went from what was said and not from the names, and it was Bedroom 2's. Rooms named alike ("the bedroom", of two) are asked which, unless one alone has a camera; a name with letters not in English ("Kök") is found
- Two looks at once: one that gives up leaves the picture to the one that waits (B11)

### Rude mode

- Same commands, the reply reworded in a request of its own: a groan, swearing, an insult; what the camera saw too. 78 of 80 in `hobo-eval --rude`, as in normal mode
- A rewording that fails says the reply as first given: it was "Ugh.", then nothing
- "Normal mode" ends it without the model (which heard "Brood Mode"), and the conversation starts afresh: the plain replies it kept were curt enough for it to carry on so
- A command after "What do you want now?" is heard alone, not as an answer with all since the last question (the camera was asked "What are you doing? Okay. What do you see?"); `awaits_answer` tells offers of more from questions

### Dashboard

- A page on Hobo's machine, live over server-sent events, React and shadcn/ui with the built page in git: bindles and their conversations, turns with timings and tool calls, a chart of time to first word, timers, rooms, what plays, the log, the models. The last 50 turns kept in `config/turns.jsonl`
- On a phone over HTTPS (`dashboard_host`): the token once, for a `__Host-` cookie; one try at a time, a wrong one answered slowly; the content policy on every answer. A taller chart there, of the last 25 turns
- For a screen reader and without colour: warnings and errors in words, Hobo going away and a wrong token read out, each turn named by what was heard, a timer tabbed to shown
- `test_dashboard.py` checks what Hobo sends against `state.ts`, each object written out within a type too: it compared the top level alone, not a conversation's messages and their calls
- Each bindle's ring of lights as a board shows it (`Session._light`, as `light_up`), for the Mac's bindle too, still for a browser that asks for less motion. Violet (`--answer`) for listening for an answer, in the chart too. Bindles with their own token that are away listed, with the last hello as each that was turned away for a wrong token (when, from where, how often: `TurnedAway`). It was shown red as turned away, which any device on the network could make it. What only a board knows (a refused certificate, a turn given up) it cannot show
- A failed tool call is a warning in the log, as it is red on its turn; a tool that broke an error
- An icon, a hobo in a patched hat, for the tab and a phone's home screen
- Each bindle's time up, since it connected, as Hobo's since it started: a board that restarts or loses its Wi-Fi starts again from 0
- A message the page cannot read opens the stream anew, not taking the next for the whole; tool arguments that are not a JSON object, or hold NaN, are refused as not JSON. Only what counts time is drawn again each second
- What is shown is made once a tick for all pages, and only while one is open (0.2 to 0.6 ms a tick, which each page cost before); a page slower than the ticks is sent what changed since it last took one in, not each tick, and one that takes in nothing for 30 s is let go. The turns are made into JSON only once another is added: 0.05 ms a tick with 50, not 0.13
- Each browser let in has a cookie of its own, kept as HMAC(it, the token) in `config/logins.json`: `hobo-logins` lists them and forgets one or all, also while Hobo runs, and a new token forgets them all. The cookie had been HMAC(the token, a constant), the same for every browser, from which a short token could be found by trying
- From the code review of 22 December 2026: its assets cached for a year, as their names change with them (B25); two alarms at one time are two rows (B19); tooltips open on a tap, for a timer's command on a phone, and each state is said in words beside its colour (S6); linted with types and checked by Prettier, with tests of its own (`npm test`), and its types held to what Hobo sends, not its keys alone (S5); the time to the first word worked out one way (`firstWord`, D7)

### ESP32-S3 bindle

- Firmware in C on ESP-IDF 5.5.7 (`firmware/`), a second client of the protocol: settings, Wi-Fi, `wss://`, hello
- `hobo-board-setup` writes the settings, the chime (from flash, so neither needs new firmware) and `hobo-ca.pem` over USB; with `--firmware` the firmware
- Mbed TLS reads Hobo's certificates (`test_tls.py`): 3.6 (ESP-IDF 5) and 4.3 (ESP-IDF 6), by name and address, TLS 1.2 and 1.3, another authority refused. Neither holds the signer to home names, which matters little: a board trusts Hobo alone
- Under QEMU (`qemu.py`), against the pretend home, as quick as the Python bindle on the same recording (command heard out 0.33 s after it, reply begun 1.56 s after); a wrong token stops it, saying what to do, and a refused certificate is tried again every 5 s, red
- Its turns step for step as `client.py`: the wake word, answers without it, "stop" and the wake word over a reply, holding, speaking unasked, turn numbers, reconnecting; the reply queued in PSRAM. `test_firmware.py` runs seven boards side by side in about 20 s
- Its wake word: `hey_hobo.tflite` built in, on TensorFlow Lite Micro with microWakeWord's front end (esp-micro-speech-features), features equal to the Mac's value for value. Under QEMU it wakes on the Mac's frame or the next, and not to the command alone; 6 ms of each 80 ms frame; 26 KB for the model, 0.8 KB for its state
- A long reply fits: Hobo sends at most 20 s ahead (`REPLY_AHEAD_SECONDS`) of the board's 87 s queue
- Back after Hobo restarts (`enable_close_reconnect`); a Hobo not yet started is not taken for a refused certificate
- Memory under QEMU through turns and Hobo restarting: nothing kept between turns or connections (each time idle on a new connection: idle straight after a turn, up to 3 KB more can be in use), at least 129 KB internal RAM free (180 KB idle), every stack at least 700 bytes from full (TLS leaves 4 KB of its 8 in the client's task, 5.9 KB in the sender's)
- Its ring of lights (`lights.c`, `led_strip`), told by `asked` and `failed` in `speak_end` (optional, for older boards and Hobos); `--lights` 0 to 100, 30 by default. Decided once per loop, so messages arriving together do not flicker; kept through a restart. Under QEMU only logged: its RMT never finishes a frame
- Sends in a task of their own (`link.c`'s sender: 8 KB of stack, 9 KB of internal RAM in all, a 26 KB queue in PSRAM). The bindle's task never waits on the network, and goes on hearing the wake word, feeding the speaker and taking Hobo's messages while a send is held up. Half a second of the microphone's audio waits behind it and more is dropped (said once), never a message. A send held up for 2 s fails and the link is made again. Nothing said for a lost link goes out on the next. The handshake that kept a failed send and the WebSocket's task from waiting on each other (`s_sending_until`, `s_lost`) is gone, and so is the room kept for messages in the inbox
- From the code review: a message nested deeper than 8 is refused (cJSON's limit, set in `CMakeLists.txt`), where 2048 deep overflowed the stack and restarted the board; keys as written, as the Python bindle reads them; messages and audio in WebSocket fragments taken whole; each task's creation checked; `main.c` logs as `main`. The main task's stack sized by hand, 5 KB (2.2 KB at most under QEMU, with Wi-Fi's start up to `esp_wifi_start`), and checked by `#error`. The WebSocket client waits up to 5 s for its lock (`CONFIG_ESP_WS_CLIENT_TX_LOCK_TIMEOUT_MS`), longer than the sender holds it (twice 2 s), so it no longer gives up the link for want of it; 4 s for the network, not 10; a ping every 20 s, answered within 20, as the Python bindle and Hobo do
- A link that stalls mid-reply no longer hangs the board for good, as a send that failed and the WebSocket's task each waited on the other (`put_in`; forced under QEMU). A 32-byte network name and a 64-hex-digit key are taken whole; an address of Hobo's it cannot use stops it, red, saying what to do; a rate it cannot play is warned of once; a reply held before it begins shows held, as on the dashboard. `esp_websocket_client` pinned to 1.9
- After a turn Hobo broke off on, what it says unasked (a timer) is not said to have failed too, nor shown amber for: only the bindle's own turns are, as in the Python bindle (`_own_turn`). A timer's command that failed, said unasked, is still amber. A case of `protocol.cases` holds it, and the firmware's count of "Hobo failed"
- `hobo-board-setup` refuses an address of another machine's that Hobo's signer allows (another `.local`, the router's name for this one), and `localhost`, which to a board is the board itself: Hobo's certificate is made for this machine's own names and addresses, and the hosts it listens on, alone. `qemu.py` no longer suggests a Hobo elsewhere, which worked only with that Hobo's config folder
- Updates over Wi-Fi: a board says in its hello what it runs (`firmware`, its ELF's SHA-256, and `machine`), and Hobo offers it the build in `firmware/build/` for that machine (`update`), once a build while Hobo runs, at a path on its own port good for one fetch within 10 minutes. The board fetches it between turns, over HTTPS checked as the link is, into the other app slot, and starts it on trial: kept once Hobo lets it in, given up for the one before when it stops for good, restarts first or has not reached Hobo in 5 minutes (the bootloader's rollback, in the first flash). One given up is not fetched again. Under QEMU, one taken and one given up in 18 s; TLS in the main task, now 8 KB, took 4.1 KB of it. A restart straight after writing otadata stopped the board under QEMU six times in eight, core 1 panicking in the ROM: it waits 0.1 s first
- Tuned without new firmware: the microphones' gain, the loopback's, the speaker's volume and the lights' colour order are settings (`hobo-board-setup --mic-gain`, `--loopback-gain`, `--volume`, `--lights-order`), each with a default for a board set up before them, as `--lights` has. The log says what the board took at start, and which gain to lower when the microphone or the loopback clipped
- From the code review of 22 December 2026: a `stop` that listens on after a question shows violet for the answer, as the dashboard does (B12); Wi-Fi's settings zeroed whole (B20); a message read as strictly as the Python bindle reads it, which now reads `listen` and the rate as a board does (S8). Its turns built for this machine and put through `protocol.cases` in under a second (`test_firmware_on_host.py`, which found `log_memory` reading what was left on the stack), and the constants it shares with the Python side read from its C (`test_firmware_constants.py`) (A7)
- From the code review of 30 December 2026, before a board came: the sound's waits given in milliseconds, not ticks (20 ms where 200 were meant, for buffers that come every 15); a read that fails part-way through a frame no longer leaves what it had, which ran past the end of a buffer; each gain goes to its own input (`--mic-gain` and `--loopback-gain` were each other's); a codec that fails to open is opened again, and one that does not answer is named and looked for again, where the board said "no memory" and started again for ever. `test_firmware_sound.py` holds all of it. An update is no longer cut off after 10 s (`server.Connection`, `FETCHING_S`)

### Security and keeping going

- Each bindle its own token (`[bindles]`; `hobo-bindle-token`, written by `hobo-board-setup`): `--new` shuts out a lost one. A wrong token answered after a wait; few unknown bindles try at once
- Settings misspelt or of the wrong type stop Hobo, saying what was meant; a token with spaces round it refused
- What runs beside the turns (timers, keeping models loaded) starts again after a failure, and says so
- A bindle that reconnects keeps its conversation; a message for another room waits for it
- A tool still running when the model's stream broke is waited for and kept in the conversation, or the server refused every later request
- A held reply the bindle never resumes or stops is let go after `HOLD_LOST_SECONDS`
- Music "everywhere" and lights in several systems say what failed, room by room; a speaker that does not answer no longer stops the rest; "40%" taken for volume and brightness
- Pages linked from Wikipedia or the news are fetched only from public addresses, checked on the connection itself
- `secrets.toml` saved with a mistake while Hobo runs, or not as UTF-8: bindles are let in by the tokens it last read, not turned away. A login that never sends its token keeps no one else out
- A wrong token, or connections that never say hello, hold up only their own address, and are logged with it: one device on the network kept every bindle and the dashboard's login out, and nothing said why
- A text to the phone that begins with "-" ("- milk", "-5 degrees") is sent as it is: osascript, which sent it through Messages then, took it for its own options, which could run a script of their own
- `hobo-board-setup` checks the chime, the firmware, the password and `--hobo-url` before it keeps or replaces a token, and never writes Hobo's own token on a board. `[music]` and `[news]` are type-checked
- A key, password or token in `config.toml`, which is in git, stops Hobo and the bindle, saying to move it (`config.secret` marks them, and keeps them out of the settings' `repr`); a `secrets.toml` others on the machine may read is warned of
- A new authority's signer vouches for the networks the machine is on when it is made, and the addresses under `host`, not every private address: one stolen could pass for no machine of another network. One made before is kept, as every device has it. Its key is kept unencrypted for 20 years still: Hobo starts unattended, with nothing to unlock it by
- `[bindles]` is checked as Hobo starts and while it runs (`kitchen = 123` let the board in by Hobo's token, or turned it away, and said nothing). `/login` takes JSON from the dashboard's own page alone (`Sec-Fetch-Site`, else `Origin`): another site's page in a browser at home could post guesses of the token. `hobo-board-setup` refuses an address Hobo's signer cannot vouch for. `hobo-certificate` prints the authority's fingerprint on Hobo's machine, to compare with the one a device shows
- A hello from someone not let in is logged with no more of its `id` than a board's 63 bytes, and without its line breaks; a line the dashboard keeps of the log is cut at 4000 characters. One as long as a picture, sent once a second from one address, kept 800 MB in the 200 lines
- A bindle back under a newer connection stops its old one's turn, as "stop" does, and what that was saying unasked is said on the new one at once: the old turn held the conversation, and wrote into it an exchange nobody heard. A timer that could not be rung, with nothing else set, was never tried again
- Two bindles with one id: a command on the older connection, which stays open, is refused with `error` and `idle`, saying to give each its own id, so that bindle's log says so and a board shows amber. It started turns on its closed session, in the same conversation as the newer one's, and only Hobo's log said there were two. A case of `protocol.cases` holds it for both bindles
- A turn that breaks off (the model server down) says "Something went wrong." in Hobo's own voice, with `failed` (amber on a board): `BROKE_OFF` went in an `error`, which both bindles only log. A model call given up on, or a reply's speaking, that fails is logged once, not lost or left to asyncio's warning
- The Mac bindle's microphone that hears nothing at all for 2 s, as one muted or that macOS no longer lets it use, is said once with what to do (System Settings > Privacy & Security > Microphone) and opened again, as a board's is (`MIC_SILENT_SECONDS`): its stream went on sending zeros, and the bindle was deaf without a word. Judged before echo cancelling, which may quiet the microphone itself
- The Mac bindle opens its microphone again when it stops (PortAudio started anew between replies to find it), and does without echo cancelling that fails, said once each: it was deaf, and the log said nothing. `--wav-in` ends with its own reply, not with what is said unasked; a `hobo_url` that can never work is refused at start; a picture from a file is sent as the camera's are (over 4 MiB, Hobo closed the connection); its settings are checked as Hobo's are; and turned away, it says which token is wrong
- The Mac bindle plays to the end a reply playing out as the link drops, and what Hobo says unasked as a reply plays out, which can be stopped; a chime the speaker failed on no longer loses the reply after it. The chime's notes no longer click
- From the code review of 22 December 2026: a `hobo-signer.pem` whose `hobo-ca.pem` was moved away stops Hobo, saying to put it back, where a new authority was made that every device needed anew; one that is not its authority's is refused (B8). The bindles' tokens read as Hobo starts are kept, for a `secrets.toml` broken before any bindle connects (B9); a setting broken while Hobo runs no longer ends it from a job that reads it (B27); a client that hangs up after its hello is no error (B26). The Mac bindle says what is wrong with a wake word or a `--wav-in` it cannot use (B24), logs a bug in taking a message with its traceback (B29), and a `--wav-in` turn it ends says so, not that the connection to Hobo was lost; it finds its microphone again only with the sounddevice that was tried (B30). Ctrl-C in any setup ends it without a traceback (S3)

### LM Studio

- Qwen3.5 35B A3B (MLX) in place of `qwen3-8b`: 119 of 121 against 120, 490 ms to the tool call against 410, 640 ms a turn against 690, and a light and the weather in one breath. Thinking off by a line in its chat template, as it ignores `reasoning_effort`
- Hobo loads its models there, the one that talks with room for a conversation, and again if LM Studio restarts or loads one with less; a change of context is followed without a restart
- The log and dashboard say when the model thinks before answering: an update may bring its chat template back, a second slower each reply
- Only LM Studio's own no to a context is kept for the run; a load cut off (LM Studio quitting, a timeout) is tried again with the context asked for

### Testing

- Pretend home (`--dry-run`) and model comparison (`hobo-eval`, which matches each expected action to one done)
- What `hobo-board-setup` writes is checked against `settings.h`
- The protocol's turns as cases both bindles take (`protocol.cases`): what Hobo sends, and the states, lights and messages that are to follow, on the Python bindle (`test_bindle_cases.py`) and on the firmware under QEMU (`test_firmware.py`). They found the `idle` above in both
- `Session` in states: a `Phase`, the `Turn` that runs (asked or unasked, begun, stopped, cut by the wake word) and the bindle's `Speaker`, in place of some 28 flags, where what one turn left set was found by the next
- `hobo-eval` holds "make it recurring" to the alarm left set (`Left`), not to the calls: a daily one set over the first, or after cancelling it, are both what was meant, and the case was lost 10 in 10
- `hobo-eval` builds its assistant as Hobo does (`home_assistant`: the conversation's settings, a memory of its own kept nowhere, `[timers] clock`), and works each day out as the case is checked (`On`), not at import
- CI on GitHub (`.github/workflows/ci.yml`): pytest and ruff on Linux, the dashboard's lint and build (and that the build in git is the one its source makes), and the firmware built and run under QEMU. The python and firmware jobs sum their tests up on the run's page, as the dashboard's Vitest does: what failed, linked to its line, and why tests were skipped (`conftest.py`)
- `Engine` holds what all bindles share and hands the timers, camera and intercom the bindles (`reach`); what they do with them moved to `timers.py`, `vision.py` and `intercom.py`. Every tool call goes into the conversation with its result through one helper (`Assistant._keep_calls`), a round once its tools are done: a warm-up sent as the wake word cut a turn's tools off no longer carries their calls without results. The tests' model server refuses any request that leaves a call unpaired, as a real one does
- From the code review of 22 December 2026: basedpyright in CI, in standard mode, with what was there in a baseline (`.basedpyright/baseline.json`); ruff's `BLE`, `B905`, `RUF043` and `ASYNC`; a test that hangs fails after 60 s; `checkout` and `setup-node` pinned by commit; the firmware's host test and the dashboard's tests in CI. Shared test helpers in `hobo_rig.py` (one model server, which refuses a call without its result, `engine`, `until`, `FakeAssistant`), and one reader of settings for both sides (`protocol.settings`)
- And its architecture: what the tools are told of a turn is set by `Assistant.ask` alone, and put back after (A4); the dashboard asks each part what it shows (`shown()`, A6); what the timers, the camera and the intercom need of a bindle is one protocol (`bindles.py`, A9); `info.py` in `web`, `weather`, `news` and `sums`, finding music in `sonos_music`, `which` in `timer_words`, and the Sonos tests in `test_sonos.py` (A8); the words the rules are made of in `words.py` (A1); every system kept by one of `Home.jobs`, the calendar too (A5)
- `uv run pytest -m "not qemu"` leaves out the firmware under QEMU, 145 s of the 195; the dashboard's stream apart from its hook (`follow` in `state.ts`), tested with a stand-in for the browser's

## Tried and dropped

Most prompt rewordings that fixed one case broke another.

- **An HMAC challenge in place of sending the token:** TLS with Hobo's authority already hides the token and proves Hobo. What was missing was a token per bindle
- **A board's clock set by SNTP, to check certificate dates:** a board trusts Hobo's authority alone, Hobo's key is made anew in memory at each start, and anyone who could pass for Hobo could as easily pass for a time server, which nothing signs. It would gain a board nothing but the need of a time server to start (the internet, or one of Hobo's, on a port of its own), and the QEMU tests one of their own
- **Hobo on the PC** (RTX 4080, 16 GB): the 35B does not fit, and LM Studio has no MLX there; the Mac has the memory and is quieter. `feature/hobo-pc-qwen-8b` (`qwen3-8b`, 121 of 122) is kept as it was on 19 December 2026
- **A Sonos leader handing its group over the app's way** (`DelegateGroupCoordinationTo`): 3.1 and 10.6 s, against 2.3 and 7.6 s for leaving them
- **Replies on the room's Sonos speaker** (`speak_in_room`): each bindle is to have a speaker; it meant no "stop" over a reply, and a port open on the network
- **Holding a reply at the first sound of a voice:** music in the room held every reply
- **Rude mode, insults in the system prompt:** three music commands lost once a speaker was called Living Room, and each rewording that mended one broke another. `qwen3-14b` with them: 37 of 80
- **Rude mode, other tries:** the rude request at the end of the conversation (read aloud one time in four), a higher temperature (two commands lost), a sigh made of noise
- **`set_timer`'s command as "only if the user said something to do":** two other cases then failed 10 in 10
- **Sending to the phone through Messages on the Mac** (an iMessage, by `osascript`): Messages, signed in to the user's own Apple ID, sent to them from it, at times into a second thread; it took the Automation permission, and pictures put in `~/Pictures` for its script; and it ran on a Mac alone. The Telegram bot does it on any machine, though not end-to-end encrypted
- **Other models**, untuned: `qwen3.5-9b`, `qwen3-14b`, `gpt-oss-20b` and Qwen3 30B A3B 2507 all did worse than `qwen3-8b`, the last saying it had done things it had not. Qwen3.5 35B A3B as GGUF: 300 ms slower to each tool than MLX, as llama.cpp reuses less of its prompt cache

## To do

### Talking

- Remember things without being asked
- Unknown rooms: "lights in the garage" is answered "already on" without a tool call. A prompt line fixes it but costs two music commands; try a larger model
- Rude mode: a sigh that sounds like one (a WAV); the command after a long reply is sometimes slow to its tool (0.9 to 1.5 s, 0.4 usual)

### Timers

- Reminders beyond the coming week ("on the 3rd")
- A named timer mid-conversation is sometimes given a command nobody asked for, and does that as it rings
- A reminder nobody gave: "set a new alarm for 7th day" came as a reminder to "call mom", `set_timer`'s example. A made-up command is dropped (`made_up`), but the same check on a reminder would drop it from "make it recurring", where it comes from the turn before

### Music

- "Repeat this song" is answered "which song?". Naming it in the tool's description fixed it, and made "previous track" name a room
- Music for a mood ("something calm for dinner"): only `GENRES` or `kind="genre"` work. An example in the tool's description cost two commands
- Music in, or moved from, a room leading others waits 1 to 10 s for Sonos to hand over; the reply could come first. Once, after several handovers in a row, the rooms left behind stopped instead of playing on

### Information

- Web search (Wikipedia answers a name better than a question)
- The 35B looks up even what it knows ("the capital of Australia"), a second more
- Read an article from a link sent from the phone
- Avanza

### Camera

- A look takes about 3 s: 1.3 s for the camera's exposure, 0.8 s for the model. Warming the camera at the wake word would save most, but light it every command
- Choose the camera by name, not number
- Act on a picture nobody asked for (motion, a doorbell); a door camera greeting

### iCloud

- Move or remove an event by voice ("no, Saturday", "cancel the dentist")
- Say what is coming unasked: a warning before an event
- Emails: what is new, and from whom, said in brief first
- Messages: read them, and say one that comes in the room ("Anna says ..."); Messages' database needs Full Disk Access
- Reminders in Apple's lists ("add milk to the shopping list"): not over CalDAV since iOS 13, so through EventKit on the Mac

### Devices

- Hue: a bridge that loses power is noticed by aiohue only after some 90 s, each command failing after 10 s meanwhile. Neither this nor a Sonos speaker found at a new address (Done) is tried against real hardware yet
- PS5: wake it from rest, say whether it is on, resting or off

### Bindles

- ESP32-S3 bindle on its board (Waveshare ESP32-S3-Audio-Board, ~$17: ESP32-S3R8, 16 MB flash, 8 MB PSRAM, ES8311 codec, ES7210 and two microphones, 7 RGB LEDs, an RTC): the microphone and speaker drafted in `sound.c` from Waveshare's schematic (V1.1) and demo code, run on no board yet. The ES7210 and ES8311 on one I2S port at 16 kHz, as the demo has them; what is played resampled to it (`resample.c`, measured here: flat to 6 kHz of Hobo's 24); the amplifier switched through the TCA9555; ESP-SR's echo cancelling (2.6, `aec_create`) on the loopback the board wires from the ES8311 into the ES7210's third input; a microphone that stops sending, or hears exact quiet, opened again. The second microphone is unused
  - To try on the board: that it sounds at all; the gains (30 dB each, the loopback's too, which may clip with the speaker loud) and the volume (60 of 100), by what the log says after each reply, each set by `hobo-board-setup` without new firmware; the echo it takes out, and "stop" heard over a reply; the stand-ins chosen in menuconfig
  - Untried as well: an update over Wi-Fi, and its rollback; its octal PSRAM (QEMU cannot start it); the wake word's speed with ESP-NN, and its false wakes with the board's microphones; the stacks with Wi-Fi and echo cancelling (its log says what each left unused: the main task's, where `sound_start` runs, and the microphone's, 8 KB); the TLS handshake's time
  - The lights: GPIO 38 and seven WS2812B are on the schematic, their colour order is not. Waveshare's demo and two ESPHome configs send RGB, the LEDs' datasheet says GRB, which a board is sent unless `--lights-order` says otherwise. Which way the one going round turns is unseen
- A camera for "what do you see?", bought once the microphone and speaker work: an ESP32 camera on a 24-pin DVP ribbon, through the slot in the case's top. The firmware says `camera` in `hello` and answers `look` with a JPEG under 1000 pixels, so the sensor's quality counts, not its size:
  - OV2640: 2 MP, fixed focus, the cheapest; dull colours, weak in dim light
  - OV5640: 5 MP, back-lit, better colour, exposure and sharpness; runs warmer. Autofocus needs code of its own (`0015/ESP32-OV5640-AF`)
  - Likely a fixed-focus OV5640: the standard lens (about 66°) reads a shopping list, a wide one (120–160°) sees the room
  - A picture is larger than `link_send`'s 2560 bytes: it needs a way of its own through the sender
- A picture on motion, from a PIR sensor
- A bindle wakes whatever runs Hobo from sleep
- A better "hey hobo": it hears the recorded voice nine times in ten, strangers eight. Retrain with each person's voice, and with TV and music

### System

- A "stop" over a reply is sometimes lost: WebRTC's echo canceller mutes the microphone while the speaker is loud. A plain adaptive filter did better in simulation
- A command over a reply without "no", "wait" or "hobo" first is ignored, as it could be the room
- Tidy the long parts once a bindle has run on its own hardware a while, least risky first: the camera out of `Session`, `Assistant._answer`, and overhearing out of `Session`. Already out: `sonos_queue.py`, `sonos_words.py`, `heard.py`, `timer_words.py` (and `read_call`), `day_words.py`, `Session`'s states (`Phase`, `Turn`, `Speaker`), and the timers', camera's and intercom's ways to the bindles out of `Engine` (`reach`)

### From the code review (December 2026)

All its items are done (above). What they left open:

- Firmware: the WebSocket client (1.9) can still close the connection while the sender writes to it (a read error, a ping unanswered, Hobo closing), which needs a write under way at that moment. The fix is in the component: its lock round `esp_transport_close`, and pings and closes written without its other lock (an issue for espressif/esp-protocols). While it waits for that lock, 4 s at most now, its task reads nothing, and a ping or pong it failed to write goes unnoticed
- The Mac bindle's microphone found again by starting PortAudio anew, untried with a real one unplugged; nor is one whose permission macOS takes back, which sends only silence (Done)

### From the code review of 22 December 2026

All its items are done (above), each by its id (B6, A1...), as the commits that made them
say; the review itself is in git, `docs/code-review-2026-12-22.md` as of `913f111`. What they
left open:

- The four rules for which room was said (A1): `sonos_words.room_said` finds "Hall" in
  "hallway", `Lights._rooms_said` does not. One rule changes which commands are taken: try
  it with `hobo-eval`
- `Session` and `Assistant` (A2, A3), under System above; with them, the tests that read
  `session._turn`

### From the code review of 30 December 2026

Done: an alarm skipped as it rings falls quiet and keeps its next day; "cancel my alarm, then
turn off the lights" does both (`done_as_it_rings` is of an alarm being set); a phone's curly
quotes; "bedroom" is not "Bedroom 2"; every room is every room when a speaker has moved, and
two rooms asked for at once are both found; "cancel all my alarms" is the alarms alone, and
may keep some ("except the 8 o'clock one"); the board's (above). Left, the most worth first:

- "No alarm this week" cancels a recurring alarm for good, and "no alarm on Fridays" skips one Friday
- A bindle whose place a newer one of its name took is refused until it reconnects, also once the newer has gone (`bindle --wav-in` beside the Mac's)
- The Mac bindle's microphone is not found again after a chime that no reply followed: the speaker stays open (`audio.py`, `_play_loop`)
- A reply that stalls for over 30 s mid-way loses the rest, on both bindles (`STUCK_SECONDS`)
- Spotify is tried once, through the first speaker found, and then not until Hobo starts again
- `/assets/%00` puts a traceback in the log without a login (`Dashboard._asset`)
- A connection that has not said hello may have Hobo hold some 75 MB (`listen`'s `max_queue`)
- "Warm white" leaves Plejd's lamps off while saying they are on; a calendar named wrongly in `[icloud]` is an empty one
- Telegram messages that waited over a minute for the ones before are answered "I was away"
- A secret of the wrong type is printed in the error; a damaged `hobo-ca.pem` is a traceback; `config/` elsewhere than the root is not ignored by git
- `hobo-board-setup` takes an address with no port; the Home panel's rows may share a key; the bindle warns every 2 s while Hobo is away
