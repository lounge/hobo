# Code review, 22 December 2026

The whole codebase at `52ff8b2`: Python (16k lines of source, 16k of tests), the dashboard's
TypeScript (3.6k), the firmware's C and C++ (2.4k), tooling and CI. Seven reviewers took a
slice each (the turn runtime; the home's integrations; timers, camera and Telegram; config,
TLS and the dashboard's server; the firmware; the dashboard's page; the bindle, tests and
tooling), and the most important findings were checked again by hand.

**✓** marks a finding confirmed by running it or by reading the lines; the others are a
reviewer's, with its evidence, not run again. Each has an id to take it up by. The status
column says what has become of it; `roadmap.md` lists what is done.

**Overall:** careful, well-reasoned code. The asyncio core holds up (no deadlock or leaked
task in the turn paths), the firmware is memory-safe as far as cppcheck, clang's
path-sensitive analyser and a reading can tell, and the security basics are right:
constant-time token checks, a `__Host-` HttpOnly SameSite=Strict cookie, a strict CSP, TLS
that fails closed on the board, the fetcher's guard against private addresses, secrets
written atomically at 0600. The bugs are at the edges, and most share one cause: the same
word rules written several times, slightly differently (A1).

## Health

| Check | Result |
|---|---|
| `pytest` | 1551 passed in 156 s; 45 s without the firmware (CLAUDE.md says ~30 s) |
| `ruff`, `eslint`, `tsc` | clean |
| ruff with `B,UP,SIM,RUF,ASYNC,PERF,PL` | 628 hits, mostly noise (S1) |
| basedpyright (not in CI) | 402 errors in its default mode, 192 in standard; mostly soco without stubs and narrowing it cannot follow. Now in CI in standard mode, over the tests too, with what was there in a baseline (S2) |
| pylint duplicate-code | no copied block of 8 lines or more: the duplication is of rules, not pasted code |
| cppcheck 2.23, clang-tidy (esp-clang 19.1.2) | one real issue (B20), otherwise clean |

## Bugs to fix first

| Id | | Where | Bug | Status |
|---|---|---|---|---|
| B1 | ✓ | `server.py:137,141` → `dashboard.py:107` | **Security.** A client without a token sends a 4 MiB hello `id`; it is logged whole, and the dashboard keeps 200 such lines: ~800 MB in ~200 s from one address. Found by two reviewers apart | fixed |
| B2 | ✓ | `heard.py:299-301` | **Privacy.** `room_to_look_in` strips digits from what was said, not from room names: "what do you see in bedroom 1" looks through **Bedroom 2**'s camera | fixed |
| B3 | ✓ | `llm.py:837,919` | `Turn.reply` is the model's last round only: what was said before a tool call is lost from the Telegram reply, the dashboard and `turns.jsonl` | fixed |
| B4 | ✓ | `bindle.c:253,291` | `s_error` is cleared only in `start_turn`: after a failed turn, a timer or a message from another room turns the ring amber and logs "Hobo failed". `client.py:304` has `_own_turn` for this | fixed |
| B5 | ✓ | `tools/hue.py:98` | Only connection, OS and timeout errors become a final `ToolError`; aiohue's `BridgeBusy`, `Unauthorized` (`AiohueException`) and HTTP errors reach the model raw, as an error to retry | fixed |
| B6 | ✓ | `tools/sonos.py:592` | `_together` keys a start by the words for 15 s, not by the turn: "play some jazz", "stop", "play some jazz" answers "OK: playing" and plays nothing | fixed |
| B7 | ✓ | `telegram.py:195-210` | The picture or voice is uploaded before the text: an upload Telegram refuses loses the written reply too | fixed |
| B8 | ✓ | `tls.py:159-167` | With only the public `hobo-ca.pem` missing (moved out to AirDrop it), a new authority is made over a working `hobo-signer.pem`: every phone and board set up again | fixed |
| B9 | ✓ | `config.py:283` against `:404` | `load_config` throws away what `_own_tokens` read, so the "as last read" fallback is empty until a bindle has connected: a secrets.toml broken before then turns boards away, the very case its docstring guards against | fixed |
| B10 | ✓ | `day_words.py:46` | `_MONTH` takes any word that starts as a month does: "am I free at 3 maybe" is a date (run) | fixed |

## Bugs, lower priority

| Id | | Where | Bug | Status |
|---|---|---|---|---|
| B11 | | `pipeline.py:786-790` | Two looks share one picture; when the first times out, the second loses it (shown by a reviewer's timed script) | fixed |
| B12 | | `bindle.c:466` | `stop` with `listen` after a reply that asked shows cyan on the board, violet on the dashboard | fixed |
| B13 | | `timers.py:547,620` | Listing and cancelling read `due`, not `at`: on the night the clocks go forward a 02:30 alarm shows as 03:30, and "cancel the 2:30 alarm" finds nothing | fixed |
| B14 | | `tools/calendars.py:585` | An `add_event` that timed out can still be added by its thread, and the retry, with a fresh uid, adds it twice | fixed |
| B15 | | `tools/plejd.py:99-102` | `close()` waits on bleak's disconnect without a timeout: shutdown can hang after Bluetooth was reset | fixed |
| B16 | | `devices.py:207,238` | The Plejd and Calendar startup notes are never replaced (`notes.append`, not `Home.note`): the dashboard keeps "not in range" after it connects | fixed |
| B17 | ✓ | `tools/sonos.py:785` | `sonos_status` takes the model's room without `_named`, which `sonos_control` and `sonos_volume` use: "what's playing?" reports only the bindle's room | fixed |
| B18 | ✓ | `timers.py:632` | `_which`'s words to strip lack `work ?days`, which four other patterns accept: "cancel the workday alarm" finds none | fixed |
| B19 | ✓ | `timers.tsx:34` | The row key `${due} ${bindle} ${label}` repeats for two unnamed alarms at one time | fixed |
| B20 | ✓ | `network.c:112` | `wifi_config_t config = {0}` zeroes the union's first member, `ap`, not `sta`: the end of `sta` is not sure to be zero. `{.sta = {0}}` | fixed |
| B21 | ✓ | `telegram.py:312,385,412`, `tools/phone.py:94`, `cli.py:324,344` | `e or 'no answer'` never falls back (an exception is true): "Telegram cannot be reached ()" | fixed |
| B22 | | `lmstudio.py:141-154` | A model reload is not held off while a timer's command asks the model (`Engine.idle` counts sessions and the chat only) | fixed |
| B23 | | `fakes.py:474`, `evaluate.py:410,427` | `made()` records the timer before when `set_timer` set none; one model timeout ends the whole `hobo-eval` run with no score | fixed |
| B24 | | `bindle/main.py:46,48` | A misspelt `wake_word`, or a `--wav-in` not at 16 kHz, is a traceback, not a message | fixed |
| B25 | ✓ | `dashboard.py:90` | `no-store` also on the content-hashed assets: about 924 kB again at every load on a phone | fixed |
| B26 | | `server.py:148,177` | The refusal's and `ready`'s `ws.send` are outside any `ConnectionClosed` handler: a client that hangs up logs a traceback at ERROR | fixed |
| B27 | | `tls.py`, `config.py:202` | `ConfigError(SystemExit)` passes every `except Exception`, `supervised`'s too: a later `_read` in a task would stop Hobo | fixed |
| B28 | | `cli.py:241-260` | `hobo-icloud-setup` writes four times with questions between: Ctrl-C leaves a new account with the old one's calendars | fixed |
| B29 | | `bindle/client.py:342` | `except Exception` round `_on_message` too: a bug in handling a message is logged as "connection to Hobo lost", with no traceback | fixed |
| B30 | | `bindle/audio.py:143-179` | Finding the microphone again uses sounddevice's private `_initialized`, `_terminate`, `_initialize`; an `AttributeError` there is never logged (`if not gone`) | fixed |

## Architecture

What works: the protocol / bindle / hobo split, with the module docstring as a real spec;
`protocol.cases` putting both bindles through the same turns; stand-ins in place of mocks;
"not the model's to decide" applied consistently; the firmware's memory set at startup.

Where the next change gets hard, by payoff:

| Id | Where | What | Status |
|---|---|---|---|
| A1 | `heard`, `timer_words`, `day_words`, `sonos_words`, `tools/base` | **Word rules in five modules.** Four rules for which room was said (`sonos_words.room_said` finds "Hall" in "hallway", `Lights._rooms_said` does not); the weekday regex written six times; two tables of number words; `squash` written again four times; `plain` and `squash` normalise differently, which is B2. B10 and B18 come from here too. One `words` module with one normaliser | partly: `words.py` holds the one normaliser, the days, the weekday pattern and the number words. The four rules for which room was said are still apart: made one, they change which commands are taken, for `hobo-eval` to judge |
| A2 | `pipeline.py:358-1194` | **`Session`, ~840 lines, ~30 mutable fields.** Cut `Voice` (synthesize, begin, send, end: written three times, and `Engine.synthesize` a fourth copy that has drifted, without the per-sentence skip), `Announcer` (speaking unasked) and `Overhearing` | deferred, as `roadmap.md` has it: once a bindle has run on its own hardware a while |
| A3 | `llm.py` | **`Assistant.history` changed in 17 places.** "Every call with its result" holds by convention; a `Conversation` that owns the history makes it one tested invariant | deferred, with A2 |
| A4 | `tools/base.py`, `llm.py:495-501` | **Context variables as an implicit contract.** `asker` set by three callers apart, never by `hobo-cli` or `hobo-eval`; `_ask` never resets the five it sets. `ask(text, *, asker, shown)` | fixed: `Assistant.ask(text, on_text, *, asker, shown)` sets them all, and puts them back once the turn is over |
| A5 | `devices.py`, `tools/hue.py`, `tools/plejd.py`, `tools/sonos.py`, `tools/calendars.py` | **Each system kept alive its own way:** four keep-alive schemes, four cadences, four notions of "away"; `Home.follow` names Hue and Sonos. A `System` protocol (start, jobs, close, tools, describe, status) | partly: every system says what is wrong through `Home.note`, and is kept by one of `Home.jobs` (the calendar too). No one interface: Hue and Plejd are one set of light tools (`Combined`), and each keeps its link as it needs |
| A6 | `dashboard.py:319-364` | **The dashboard reaches into `Engine`** (`e.timers.timers`, `Timer.again()`, `chat.trouble`...). A `shown()` on each part, as `calendar.shown()` is | fixed: `Timer.shown`, `Timers.shown`, `Chat.shown` |
| A7 | `firmware/`, `test_firmware.py` | **Parity tested only under QEMU**, which is how B4 and B12 got through. `bindle.c` needs only its own headers: build it for the host with stubs (as `features_on_host.c`) and run `protocol.cases` on it in milliseconds; and test the constants C and Python share (`STUCK`, `SETTLE`, `REPORT`, `VOICE_RATE`, `MOST_RATE`, `MIC_RATE`, `CHIM`) as `test_board.py` does `settings.h` | fixed: `test_firmware_on_host.py`, `test_firmware_constants.py` |
| A8 | `tools/sonos.py`, `tools/info.py`, `timers.py`, `test_tools.py` | **Modules to split:** sonos (finding music; rooms), info (fetch, weather, news, sums, which share nothing), `_which` from `timers.py` into `timer_words`, `test_tools.py` (85% Sonos and Spotify) | fixed: `sonos_music.py`; `web.py`, `weather.py`, `news.py`, `sums.py`; `timer_words.which`; `test_sonos.py` |
| A9 | `timers.py:298`, `vision.py:92`, `intercom.py:42` | Three `reach` seams each poke at `Session` with a second hook for stand-ins; one `Bindles` protocol | fixed: the `Bindle` protocol (`bindles.py`). The pretend home's stand-in hooks stay: `hobo-eval` goes by them |

## Duplication

| Id | What | Where | Fix | Status |
|---|---|---|---|---|
| D1 | Config loaders | `bindle/config.py` and `hobo/config.py`: `_read`, `_fits`, `_kind`, "did you mean", the refusal of a secret, already drifting | `protocol.settings` | fixed |
| D2 | A wrong token answered slowly | `server.py`, `dashboard.py` (`WRONG_S` twice, two `compare_digest` wrappers) | one helper | fixed |
| D3 | HTTP helpers | two redirect loops (`ICloud._ask`, `info.http_get`), `_cap` twice, `str(e) or type(e).__name__` eight times | `follow()`, `why(e)` | fixed |
| D4 | Wake word scoring | copied into `tools/train_micro_wake_word.py`; the two training scripts share seven private names | load `wakeword.py` by path; public names | fixed |
| D5 | Test helpers | the wait-until helper five times, 12 hand-made `Engine`s, two `FakeAssistant`s, `_chunk` twice | a `hobo_rig.py`, as `bindle_rig.py` | fixed |
| D6 | Test model server | `test_server.py`'s does not refuse a call left without its result, the rule CLAUDE.md calls critical; `test_llm.py`'s does | share one | fixed |
| D7 | Dashboard page | `midnight()` twice; the time to the first word worked out three ways, which disagree; the warning badge five times; `One` and `Typed` | `format.ts`, a `WarnBadge` | fixed |
| D8 | Firmware | `FRAME_BYTES` twice (`link.c`, `stand_in.c`) | `sound.h` | fixed |

## Standards

| Id | Language | What | Status |
|---|---|---|---|
| S1 | Python | ruff: turn on `BLE` (no violation, and 54 `# noqa: BLE001` already written for it), `B905` (`llm.py:807`, a `zip` that can drop a turn), `RUF043` (dots in `match=`), `ASYNC` (`input()` in `async def`, `cli.py:155,169,171`). Not `PLR2004` or `PLC0415` | fixed: on in `pyproject.toml`; a `zip` that may be uneven says so |
| S2 | Python | basedpyright in standard mode in CI, with a baseline. Real: `secret()` returns `str \| int` (16 errors), `evaluate.py:360` a tuple for a list. TypedDicts for the shapes `state.ts` mirrors | fixed: in CI, `.basedpyright/baseline.json`. No TypedDicts: `test_dashboard.py` now holds the page's types to what Hobo sends |
| S3 | Python | `tls.py:162` `assert` for a check `-O` removes; Ctrl-C in the Hue, Plejd and Spotify setups is a traceback; `pipeline.Turn` beside `llm.Turn` (call the latter `Answer`) | fixed |
| S4 | Python | pyplejd's private `_state`, `_client` and a patched `get_details` under `pyplejd>=0.22` with no upper bound | fixed: `pyplejd>=0.22,<0.23` |
| S5 | TypeScript | `recommendedTypeChecked` (the `JSON.parse` casts in `state.ts`); `noUncheckedIndexedAccess` and `exactOptionalPropertyTypes` cost four harmless errors; `tsconfig.node.json` without `strict`; the parity test compares key names, not types; no test of the stream's merge or `byDay` | fixed |
| S6 | TypeScript | Tooltips never open on touch, so a timer's command cannot be seen on a phone; some states told by colour alone; Prettier not checked, and `npm run format` would rewrite a shadcn file | fixed |
| S7 | C | `settings.c:44-56` seven `if`s without braces; `on_wifi`, `on_address` without `(void)arg`; `ITEM_BYTES` assumes the ring buffer's private header; `s_state` in `wake_word.cc` and `bindle.c`; the full certificate bundle built in and never used; no `#error` for the mDNS setting `.local` needs | fixed, but the certificate bundle, which this review had wrong: it is left out at link time |
| S8 | C | cJSON read more loosely than Python: a `turn` as a string kept, `"listen": 1` not listened on, trailing text accepted (`cJSON_ParseWithOpts(..., 1)`) | fixed: the Python bindle reads `listen` and the rate as strictly (`protocol.cases`) |
| S9 | Tests and CI | 11 tests assert wall-clock time; no per-test timeout (`pytest-timeout`); 68 reads of `session._turn`; 9 assertions that a log line is absent; `checkout` and `setup-node` not pinned by commit | fixed (`timeout = 60`, `test_absent_log_lines.py`), but the reads of `session._turn`, which go with A2 |

## How the firmware was analysed

cppcheck from Homebrew, over the board build's `firmware/build/compile_commands.json`
(`--file-filter='*/firmware/main/*'`, `-DFLATBUFFERS_LITTLEENDIAN=1`, `'-Dasm(x)='`).
clang-tidy from ESP-IDF's esp-clang (`idf_tools.py install esp-clang`), Homebrew's cannot
read the Xtensa flags: over a copy of that database with the `@build/toolchain/cflags`
response file expanded, the gcc-only flags taken out (`-mlongcalls`,
`-mdisable-hardware-atomics`, `-fstrict-volatile-bitfields`...) and
`--target=xtensa-esp-elf -mcpu=esp32s3` put in, with `clang-analyzer-*`, `bugprone-*`,
`performance-*`, `cert-*`, `concurrency-*` and `misc-*`.
