// The bindle's turns, as packages/bindle/src/bindle/client.py takes them: its docstrings and
// comments say why each step is as it is, and this follows it step for step. One task does
// all of it, as the Python bindle's one event loop does, so that nothing it keeps is
// changed under it: what Hobo sends (link.c) and what the microphone hears (audio.c) each
// come to it in order, from tasks of their own, which tell it when there is something. What
// it says goes to Hobo through a task of link.c's own, so that it never waits on the network.
//
// While Hobo works and the reply plays it goes on listening. The wake word there
// interrupts, and what follows it is the next command. The rest of what is heard is sent
// to Hobo, which listens to it for "stop"; while a reply plays, only if the speaker's own
// sound is taken out of it (sound_cancels_echo).
//
// The lights are the board's own, which the Python bindle has none of: what they show is
// worked out here from what the bindle keeps (light_up), with what Hobo says of a reply
// that the bindle need not act on (`asked`, `failed`).

#include "bindle.h"

#include <stdio.h>
#include <string.h>

#include "audio.h"
#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lights.h"
#include "link.h"
#include "update.h"
#include "wake_word.h"

static const char *TAG = "bindle";

// Back to idle if Hobo goes quiet mid-turn. While a reply plays this counts from the last
// thing Hobo sent, so a long reply that keeps coming is not cut short.
#define STUCK_US (30 * 1000000LL)
// After a reply, before listening: its last echo must not be heard.
#define SETTLE_US (250 * 1000LL)
#define VOICE_RATE 24000  // a reply's, unless speak_start says otherwise
// How long it waits for something to do at most: an ending reply is looked at that often.
#define LOOK_EVERY pdMS_TO_TICKS(40)
#define WARN_US (3000 * 1000LL)  // how long the lights say a turn went wrong, after it
// How often Hobo is told how much of what it sent is still to play, while it plays: as
// REPORT_SECONDS in client.py.
#define REPORT_US (500 * 1000LL)

typedef enum { OFFLINE, IDLE, LISTENING, WAITING, SPEAKING } state_t;

static const char *const STATES[] = {"offline", "idle", "listening", "waiting", "speaking"};

static state_t s_state = OFFLINE;
static int64_t s_since;  // when it came to that state, µs
static bool s_ready;     // Hobo has answered hello on this connection
static bool s_hearing;   // the microphone has been started
// Counts the wakes sent. Hobo marks what it sends with the number of the wake it answers,
// so what is left of an interrupted turn can be told apart.
static int s_turn;
// Of the reply being played, as Hobo says it in speak_start: 0 if it cannot be played.
static int s_rate = VOICE_RATE;
// The `turn` of that speak_start, -1 for what Hobo says unasked: on `played` (report_played).
static int s_speech_turn = -1;
static int64_t s_reported_at;  // when Hobo was last told what is still to play, µs
static int64_t s_reported_ms = -1;  // and what that was, ms
static bool s_held;  // Hobo has said to hold the reply: someone is talking over it
static int64_t s_last_heard;  // when Hobo last sent anything, µs
// The reply has all come, and is being played out, before listening on or going idle.
static struct {
    bool on;
    bool listen;
    bool asked;  // what is listened for is the answer to what it asked
    int64_t quiet_at;  // when it had played out, µs; 0 before
    const char *trouble;
} s_ending;
// How the turn is going, from the wake word on, for what is said at its end: of the bindle's
// own turns, a command or an answer listened for, as the Python bindle's `_own_turn`, and
// not of what Hobo says unasked, which answers none. After a turn that went wrong, a timer
// that rang well was said to have failed too, and shown amber.
static bool s_own_turn;
static bool s_replied;
static char s_error[128];
static char s_heard[128];
static char s_trouble[192];
// What the lights show besides the state (light_up).
static bool s_answering;      // listening for the answer to what the reply asked
static bool s_failed;         // the reply says that something was not done
static int64_t s_warn_until;  // the turn went wrong: the lights say so until then, µs
static bool s_broken;         // turned away, or Hobo's certificate refused: a person must act
// The chime it listens with, straight from flash, as hobo-board-setup wrote it.
static const uint8_t *s_chime;
static size_t s_chime_bytes;
static int s_chime_rate;
static link_item_t s_item;
static int16_t s_frame[MIC_FRAME_SAMPLES];
static const settings_t *s_settings;
// The path of the firmware Hobo has for the board, once it has said to fetch it: the board
// does so before it does anything else.
static char s_update[128];
// What cJSON takes for a message, from one piece of memory had at startup, not from the heap
// message by message: emptied before each. A message from Hobo is a handful of fields in at
// most LINK_MOST bytes, and takes about that; one that needs more than this is not one of
// Hobo's, and cJSON fails on it as on any that is not JSON. cJSON's hooks are the whole
// firmware's: it is used in this task alone (link.c writes the hello at link_start, here).
#define JSON_POOL (4 * LINK_MOST)
// cJSON recurses on this task's stack for each array or object nested in another, which the
// pool does not bound: a hundred `[`, which take little of it, overflowed the stack. cJSON is
// built to fail on a message nested deeper than this (../CMakeLists.txt), and the stack is
// sized for it (main.c). Hobo's messages are not nested at all.
#define JSON_DEPTH 8
#if CJSON_NESTING_LIMIT > JSON_DEPTH
#error "cJSON reads messages nested deeper than the bindle's stack is sized for: see \
CMakeLists.txt"
#endif
static uint8_t *s_pool;
static size_t s_pool_used;

static void *from_pool(size_t bytes) {
    size_t at = (s_pool_used + 7) & ~(size_t)7;  // cJSON keeps doubles
    if (at + bytes > JSON_POOL) {
        return NULL;
    }
    s_pool_used = at + bytes;
    return s_pool + at;
}

static void back_to_pool(void *p) {
    (void)p;  // all of it goes back at once, before the next message
}

static int64_t now(void) {
    return esp_timer_get_time();
}

// The chime in partition `chime`; its layout is in packages/hobo/src/hobo/board.py.
static void load_chime(void) {
    const esp_partition_t *part = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_UNDEFINED, "chime");
    struct {
        char magic[4];
        uint32_t rate, length;
    } head;
    const void *mapped;
    esp_partition_mmap_handle_t handle;
    if (!part || esp_partition_read(part, 0, &head, sizeof(head)) != ESP_OK
        || memcmp(head.magic, "CHIM", 4) || !head.rate || !head.length
        || head.length > part->size - sizeof(head)
        || esp_partition_mmap(part, 0, sizeof(head) + head.length, ESP_PARTITION_MMAP_DATA,
                              &mapped, &handle) != ESP_OK) {
        ESP_LOGI(TAG, "no chime");
        return;
    }
    s_chime = (const uint8_t *)mapped + sizeof(head);
    s_chime_bytes = head.length;
    s_chime_rate = head.rate;
    ESP_LOGI(TAG, "a chime of %.2f s", s_chime_bytes / 2.0 / s_chime_rate);
}

// What is left of its memory, each time it falls idle: a board left on for weeks runs out if
// a turn or a lost connection keeps any. Each stack is sized by hand, and was never more than
// this short of overflowing, which restarts the board.
static void log_memory(void) {
    // Ours, the WebSocket client's and the sender's, where TLS runs, and lwIP's and
    // ESP-IDF's own.
    static const char *const TASKS[] = {"main", "websocket_task", "sender", "speaker",
                                        "microphone", "lights", "console", "tiT", "sys_evt",
                                        "esp_timer", "wifi"};
    char stacks[192] = "";  // with none of them there, as built for this machine (tests/)
    size_t at = 0;
    for (size_t i = 0; i < sizeof(TASKS) / sizeof(TASKS[0]) && at < sizeof(stacks); i++) {
        TaskHandle_t task = xTaskGetHandle(TASKS[i]);
        if (task) {  // each is there only where it is needed
            at += snprintf(stacks + at, sizeof(stacks) - at, " %s %u", TASKS[i],
                           (unsigned)uxTaskGetStackHighWaterMark(task));
        }
    }
    ESP_LOGI(TAG, "memory free: %u bytes inside, %u at the least, and %u in PSRAM; stacks "
             "never used:%s", (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM), stacks);
}

static void set_state(state_t state) {
    if (state != s_state) {
        ESP_LOGI(TAG, "%s", STATES[state]);
        if (state == IDLE) {
            log_memory();
        }
    }
    s_state = state;
    s_since = now();
}

// What the lights show: what the bindle is doing, from all it keeps. Once each time round
// its loop, so that what passes in one go, as a listening_end and a speak_start that came
// together, does not flicker by.
static void light_up(void) {
    lights_t show;
    switch (s_state) {
    case IDLE:
        show = now() < s_warn_until ? LIGHTS_TROUBLE : LIGHTS_IDLE;
        break;
    case LISTENING:
        show = s_answering ? LIGHTS_ANSWER : LIGHTS_LISTENING;
        break;
    case WAITING:
        // A reply can be held before it comes, when someone talks over Hobo's work on it.
        show = s_held ? LIGHTS_HELD : LIGHTS_WAITING;
        break;
    case SPEAKING:
        // A reply that says something was not done is amber from its speak_end, which comes
        // as it starts to play unless it is long, and for a while after (turn_over).
        show = s_failed ? LIGHTS_TROUBLE : s_held ? LIGHTS_HELD : LIGHTS_SPEAKING;
        break;
    default:
        show = LIGHTS_OFFLINE;
        break;
    }
    lights_show(s_broken ? LIGHTS_BROKEN : show);
}

// `wake`, with whatever else it says ("follow_up", "interrupted") set.
static void send_wake(const char *also) {
    static char message[64];
    snprintf(message, sizeof(message), "{\"type\":\"wake\",\"turn\":%d%s%s%s}", s_turn,
             also ? ",\"" : "", also ? also : "", also ? "\":true" : "");
    link_send(message);
}

// Tell Hobo how much of what it sent to say the speaker still has to play (see protocol):
// what has changed since it was last told, and that it has all been played out (`done`).
static void report_played(bool done) {
    static char message[80];
    int64_t left_ms = audio_left_us() / 1000;
    s_reported_at = now();
    if (left_ms == s_reported_ms && !done) {
        return;
    }
    s_reported_ms = left_ms;
    int at = snprintf(message, sizeof(message), "{\"type\":\"played\",\"left\":%d.%02d",
                      (int)(left_ms / 1000), (int)(left_ms % 1000 / 10));
    if (s_speech_turn >= 0) {
        at += snprintf(message + at, sizeof(message) - at, ",\"turn\":%d", s_speech_turn);
    }
    snprintf(message + at, sizeof(message) - at, "%s}", done ? ",\"done\":true" : "");
    link_send(message);
}

// Listen to what is said, with the chime: the person hears that the bindle is on and
// listens. The microphone's audio goes to Hobo all the same while it plays, or the first
// words of "hey hobo, lights off" said in one breath would be lost.
static void listening(void) {
    set_state(LISTENING);
    if (s_chime) {
        audio_play(s_chime, s_chime_bytes, s_chime_rate);
    }
}

static void start_turn(void) {
    s_turn++;
    s_own_turn = true;
    s_replied = false;
    s_error[0] = s_heard[0] = '\0';
    s_answering = s_failed = false;
    s_warn_until = 0;  // what went wrong before is past: this is heard
    listening();
}

static void stop_waiting(void) {
    s_ending.on = false;
}

// Stop the speaker at once, and stop waiting for it to finish.
static void hush(void) {
    stop_waiting();
    s_held = false;
    audio_stop();
}

// Play what is left of a reply that was held, if one was.
static void play_on(void) {
    s_held = false;
    audio_resume();
}

// Listen for what the person says next, as if the wake word had been said: with `asked`,
// the answer to what the reply asked.
static void listen_on(bool asked) {
    play_on();
    s_answering = asked;
    s_failed = false;  // said, and shown as it was
    s_own_turn = true;  // also after what was said unasked: the person answers it
    s_turn++;
    send_wake("follow_up");  // before the state changes, so no audio can reach Hobo first
    listening();
}

// Say how the turn went, if it went wrong.
static void turn_over(const char *trouble) {
    bool own = s_own_turn;
    s_own_turn = false;
    // The lights say so too, if something was not done or the turn went wrong: also after
    // what was said unasked, a timer's command that could not be done. Hobo's error is of
    // the bindle's own turn alone. Not for a turn with no command in it, as a false wake or a
    // cough makes: that is no trouble.
    if (trouble || s_failed || (own && s_error[0])) {
        s_warn_until = now() + WARN_US;
    }
    if (!own) {
        return;  // what it says of a turn is of its own, as the Python bindle's
    }
    if (!trouble && s_error[0]) {
        snprintf(s_trouble, sizeof(s_trouble), "Hobo failed: %s", s_error);
        trouble = s_trouble;
    } else if (!trouble && !s_replied) {
        if (s_heard[0]) {
            snprintf(s_trouble, sizeof(s_trouble),
                     "Hobo heard \"%s\", which it did not take as a command", s_heard);
        } else {
            snprintf(s_trouble, sizeof(s_trouble), "Hobo heard no command");
        }
        trouble = s_trouble;
    }
    if (trouble) {
        ESP_LOGW(TAG, "turn %d: %s", s_turn, trouble);
    }
}

static void finish_turn(const char *trouble) {
    play_on();  // a reply held for someone talking, which never came or ended
    wake_word_reset();
    set_state(IDLE);
    turn_over(trouble);
}

// Let the reply play out, then listen for the answer or for the wake word. The microphone
// counts only once the speaker is quiet, or it would hear the reply.
static void end_reply(bool listen, bool asked, const char *trouble) {
    s_ending.on = true;
    s_ending.listen = listen;
    s_ending.asked = asked;
    s_ending.quiet_at = 0;
    s_ending.trouble = trouble;
}

static void on_frame(const int16_t *frame) {
    switch (s_state) {
    case IDLE:
        if (wake_word_heard(frame)) {
            start_turn();
            send_wake(NULL);
        }
        break;
    case LISTENING:
        link_send_audio(frame, MIC_FRAME_SAMPLES);
        break;
    case WAITING:
    case SPEAKING:
        if (wake_word_heard(frame)) {
            // The wake word over Hobo's work or its reply: another command in place of the
            // one being answered.
            ESP_LOGI(TAG, "interrupted");
            hush();
            start_turn();
            send_wake("interrupted");
        } else if (s_state == WAITING || s_held || sound_cancels_echo()) {
            // For Hobo to hear a "stop" in. Over a reply that needs the speaker's sound
            // taken out, or Hobo would hear only itself. A reply that is held makes no
            // sound to take out, and Hobo must hear the person finish to say what is to
            // become of it.
            link_send_audio(frame, MIC_FRAME_SAMPLES);
        }
        break;
    default:
        break;
    }
    if ((s_state == LISTENING || s_state == WAITING) && now() - s_since > STUCK_US) {
        ESP_LOGW(TAG, "no answer from Hobo; giving up on this turn");
        finish_turn("Hobo did not answer");
    }
}

// A field of a message, by its name in that case alone, as the Python bindle reads them:
// cJSON_GetObjectItem takes "Type" for "type".
static const cJSON *item(const cJSON *m, const char *name) {
    return cJSON_GetObjectItemCaseSensitive(m, name);
}

static const char *field(const cJSON *m, const char *name) {
    const cJSON *f = item(m, name);
    return cJSON_IsString(f) ? f->valuestring : "";
}

static bool is_set(const cJSON *m, const char *name) {
    return cJSON_IsTrue(item(m, name));
}

// Returns false if Hobo has turned the bindle away.
static bool on_message(const char *text) {
    s_pool_used = 0;
    // As strictly as the Python bindle reads them (json.loads): nothing after the message.
    cJSON *m = cJSON_ParseWithOpts(text, NULL, true);
    const char *kind = field(m, "type");
    const cJSON *turn = item(m, "turn");
    // A turn of this one, or of none: one that is not a number is of none it took, as to the
    // Python bindle, which only keeps what has its own number, or none.
    bool ours = !turn || cJSON_IsNull(turn)
                || (cJSON_IsNumber(turn) && turn->valuedouble == s_turn);
    bool taken = true;
    if (!kind[0]) {
        ESP_LOGW(TAG, "not a protocol message: %.80s", text);
    } else if (!ours) {
        // Left over from a turn that was interrupted. Its audio is not played either: only
        // a speak_start let through leads to speaking. A turn given up on (STUCK_US) keeps
        // its number: the bindle stops waiting for it, but a reply that comes later for that
        // turn is still played.
        ESP_LOGD(TAG, "ignoring %s from an earlier turn", kind);
    } else if (!strcmp(kind, "ready")) {
        s_ready = true;
        s_broken = false;  // it trusts Hobo, and Hobo it
        update_kept();  // a firmware that got this far is good
        if (!s_hearing) {
            s_hearing = true;
            audio_listen(xTaskGetCurrentTaskHandle());
        }
    } else if (!strcmp(kind, "listening_end")) {
        if (s_state == LISTENING) {  // not once the command has been given up on
            // The wake word that started this command is still in the model's ears, and
            // must not be taken for an interruption of it.
            wake_word_reset();
            set_state(WAITING);
        }
    } else if (!strcmp(kind, "transcript")) {
        snprintf(s_heard, sizeof(s_heard), "%s", field(m, "text"));
        ESP_LOGI(TAG, "heard: %s", s_heard[0] ? s_heard : "(nothing)");
    } else if (!strcmp(kind, "speak_start")) {
        if (s_state == LISTENING) {
            // Hobo stops answering an earlier command when told of a new one, but what it
            // had sent by then still arrives. Playing it would stop the new command from
            // being heard.
            ESP_LOGD(TAG, "ignoring the rest of an earlier reply");
        } else {
            // As the Python bindle: a reply at a rate that cannot be played is not, and the
            // turn goes on.
            const cJSON *rate = item(m, "rate");
            s_rate = !rate ? VOICE_RATE
                     : cJSON_IsNumber(rate) && rate->valuedouble == rate->valueint
                               && audio_can_play(rate->valueint)
                         ? rate->valueint
                         : 0;
            if (!s_rate) {
                ESP_LOGW(TAG, "Hobo sent a reply at a rate that cannot be played: %.80s", text);
            }
            s_speech_turn = cJSON_IsNumber(turn) ? turn->valueint : -1;
            s_reported_at = now();
            s_reported_ms = -1;
            s_failed = false;
            set_state(SPEAKING);
        }
    } else if (!strcmp(kind, "speak_end") || !strcmp(kind, "idle")) {
        bool ended = !strcmp(kind, "speak_end");
        if (s_state == SPEAKING) {
            if (!ended) {
                // The turn is over, and the hold with it: a reply kept for someone who
                // talked over it would otherwise never play out, nor end. Also one that
                // had ended, held as it played out: the end waits for it.
                play_on();
            }
            // Also on idle: Hobo sends it when a reply breaks off half-way, and listening
            // again before that has played would hear itself.
            if (!s_ending.on) {  // or the reply has ended already and is playing out
                if (ended) {
                    s_replied = true;
                    s_failed = is_set(m, "failed");
                }
                end_reply(ended && is_set(m, "listen"), ended && is_set(m, "asked"), NULL);
            }
        } else if (s_state == WAITING || (!ended && s_state == LISTENING)) {
            // Idle while listening means nothing was said. The end of a reply while
            // listening is what is left of an earlier one, as above.
            finish_turn(NULL);
        }
    } else if (!strcmp(kind, "stop")) {
        if (s_state == WAITING || s_state == SPEAKING) {
            // Hobo heard "stop". With `listen`, more than that: it wants the rest said
            // again, now that it is quiet.
            ESP_LOGI(TAG, "stopped");
            // Stopped as a question played out, after its speak_end: what follows is its
            // answer, as Hobo takes it (and the dashboard shows it), not a command.
            bool asked = s_ending.on && s_ending.asked;
            hush();
            s_replied = true;  // it did answer; being cut off is no trouble
            if (is_set(m, "listen")) {
                listen_on(asked);
            } else {
                finish_turn(NULL);
            }
        }
    } else if (!strcmp(kind, "look")) {
        // Hobo asks only a bindle that says it has a camera, which this one does not.
        char answer[96];
        if (cJSON_IsNumber(turn)) {
            snprintf(answer, sizeof(answer), "{\"type\":\"image\",\"failed\":\"this bindle "
                     "has no camera\",\"turn\":%d}", turn->valueint);
        } else {
            snprintf(answer, sizeof(answer),
                     "{\"type\":\"image\",\"failed\":\"this bindle has no camera\"}");
        }
        link_send(answer);
    } else if (!strcmp(kind, "pause")) {
        if (s_state == WAITING || s_state == SPEAKING) {
            // Someone is talking over the reply, or over Hobo's work on it. It is kept, not
            // dropped: Hobo says which it is to be when they have finished.
            ESP_LOGI(TAG, "holding the reply");
            s_held = true;
            audio_pause();
        }
    } else if (!strcmp(kind, "resume")) {
        ESP_LOGI(TAG, "playing on");
        play_on();
    } else if (!strcmp(kind, "update")) {
        // Hobo sends it once it has let the bindle in, which takes no turn then; one that
        // came in a turn would cut it off, and is let pass.
        const char *path = field(m, "path");
        if (s_state != OFFLINE && s_state != IDLE) {
            ESP_LOGW(TAG, "not updating in the middle of a turn");
        } else if (path[0] != '/' || strlen(path) >= sizeof(s_update)) {
            ESP_LOGW(TAG, "not a path to fetch the firmware from: %.80s", path);
        } else {
            snprintf(s_update, sizeof(s_update), "%s", path);
        }
    } else if (!strcmp(kind, "error")) {
        snprintf(s_error, sizeof(s_error), "%s", field(m, "message"));
        ESP_LOGE(TAG, "Hobo: %s", s_error);
        taken = s_ready;  // before ready: it will not take the bindle
    }
    cJSON_Delete(m);
    return taken;
}

static void on_audio(const char *data, size_t length) {
    if (s_state == SPEAKING && s_rate) {
        audio_play(data, length, s_rate);
    }
}

// The connection has gone, perhaps in the middle of a turn; `refused`, as Hobo's certificate
// is not one the board trusts.
static void on_lost(bool refused) {
    bool mid_turn = s_state == LISTENING || s_state == WAITING || s_state == SPEAKING;
    stop_waiting();
    s_ready = false;
    s_broken = refused;
    set_state(OFFLINE);
    play_on();  // nobody is left to say so
    if (mid_turn) {
        turn_over("the connection to Hobo was lost");
    }
}

// Stop serving, for what only setting the board up again puts right, and say so with the
// lights. Not returned from: this is app_main's task, which ESP-IDF deletes when app_main
// returns, and the microphone's task, once Hobo has been there, goes on telling it of each
// frame.
static void stop_for_good(void) {
    update_failed();  // a firmware on trial goes back to the one before, which got this far
    s_broken = true;
    light_up();
    vTaskSuspend(NULL);
}

// What is not done on a message or a frame, but when the time has come.
static void look_at_the_time(void) {
    int64_t t = now();
    // Hobo is there, and what had arrived of a reply before the connection was lost has
    // been played: the wake word is not listened for over it.
    if (s_state == OFFLINE && s_ready && !audio_playing()) {
        wake_word_reset();
        set_state(IDLE);
    }
    if (s_state == SPEAKING && !s_ending.on && t - s_last_heard > STUCK_US) {
        ESP_LOGW(TAG, "Hobo stopped half-way through its reply; giving up on it");
        play_on();  // a held reply would never play out, and this waits for it to
        end_reply(false, false, "Hobo stopped half-way through its reply");
    }
    if (s_state == SPEAKING && !s_held && t - s_reported_at >= REPORT_US) {
        report_played(false);
    }
    if (s_ending.on && !audio_playing()) {
        if (!s_ending.quiet_at) {
            s_ending.quiet_at = t;
            report_played(true);  // before the `wake` that listens on
        }
        if (!s_ending.listen || t - s_ending.quiet_at >= SETTLE_US) {
            stop_waiting();
            if (s_ending.listen) {
                listen_on(s_ending.asked);
            } else {
                finish_turn(s_ending.trouble);
            }
        }
    }
}

// Fetch the firmware Hobo has for the board, and start it: what it was doing is done with.
// Only the board's lights say so, as Hobo sees the bindle go.
static void update(void) {
    static char path[sizeof(s_update)];
    memcpy(path, s_update, sizeof(path));
    s_update[0] = '\0';
    ESP_LOGI(TAG, "updating");
    lights_show(LIGHTS_WAITING);
    link_stop();
    update_run(s_settings, path);
}

void bindle_run(const settings_t *s) {
    s_settings = s;
    s_pool = heap_caps_malloc(JSON_POOL, MALLOC_CAP_SPIRAM);
    if (!s_pool) {
        ESP_LOGE(TAG, "no PSRAM for reading Hobo's messages");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    cJSON_InitHooks(&(cJSON_Hooks){.malloc_fn = from_pool, .free_fn = back_to_pool});
    load_chime();
    wake_word_start();
    audio_start(s);
    if (!link_start(s, xTaskGetCurrentTaskHandle())) {
        stop_for_good();
    }
    for (;;) {
        ulTaskNotifyTake(pdTRUE, LOOK_EVERY);
        while (link_receive(&s_item)) {
            s_last_heard = now();
            if (s_item.kind == LINK_LOST) {
                on_lost(s_item.length && s_item.data[0]);
            } else if (s_item.kind == LINK_AUDIO) {
                on_audio(s_item.data, s_item.length);
            } else if (!on_message(s_item.data)) {
                link_stop();
                ESP_LOGE(TAG, "turned away: Hobo's token is not this one. Set the board up "
                         "again with hobo-board-setup");
                stop_for_good();
            }
        }
        while (audio_heard(s_frame)) {
            on_frame(s_frame);
        }
        look_at_the_time();
        light_up();
        if (s_update[0]) {
            update();
        }
    }
}
