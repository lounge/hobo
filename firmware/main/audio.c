// The microphone's frames and the speaker's queue. Each has a task of its own, so that the
// microphone is heard and the reply played whatever the bindle is doing meanwhile.

#include "audio.h"

#include <string.h>

#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "sdkconfig.h"

#if !CONFIG_SPIRAM
#error "The board's PSRAM is off: firmware/sdkconfig was made before sdkconfig.defaults turned \
it on, and ESP-IDF keeps what it says. Delete it and build again."
#endif

static const char *TAG = "audio";

// What the speaker's queue holds, in PSRAM: about 87 s of Hobo's voice at 24 kHz. Hobo sends
// a reply sentence by sentence as it is made, but no more than 20 s ahead of the speaker
// (REPLY_AHEAD_SECONDS in its pipeline.py), and a long one fits with room to spare. A power
// of two, so that the positions in it, counted from the start, wrap around with it.
#define QUEUED_BYTES (4 * 1024 * 1024)
// The speaker is given its audio in steps this long: a pause or a stop takes hold between two.
#define STEP_MS 40
#define MOST_RATE 48000
#define FRAMES_KEPT 4  // heard and not yet taken: 320 ms. More are dropped, never waited for
#define TASK_STACK 4096
// The microphone's task runs sound_listen, and in it the board's echo cancelling, which
// ESP-SR's own examples run in a task of 8 KB. The log says what a board left unused of
// it, at each idle.
#if CONFIG_BINDLE_SOUND_BOARD
#define HEAR_STACK 8192
#else
#define HEAR_STACK TASK_STACK
#endif
#define TASK_PRIORITY 6  // above the link's 5 (link.c): the sound must keep time

// How each piece of audio begins in the queue.
typedef struct {
    uint32_t rate;
    uint32_t bytes;
} piece_t;

static TaskHandle_t s_listener;
static TaskHandle_t s_hearer;  // the microphone's task
static QueueHandle_t s_frames;
static StaticQueue_t s_frames_queue;
static uint8_t s_frames_storage[FRAMES_KEPT * MIC_FRAME_SAMPLES * sizeof(int16_t)];
static int16_t s_frame[MIC_FRAME_SAMPLES];  // the microphone task's

// The speaker's queue: a ring, with what is put in and taken out of it counted in bytes from
// the start, so that in - out is what is queued. All of it under s_lock.
static SemaphoreHandle_t s_lock;
static StaticSemaphore_t s_lock_storage;
static TaskHandle_t s_player;
static uint8_t *s_queue;
static size_t s_in, s_out;
static size_t s_left;   // bytes still to play of the piece being played
static int s_rate;      // and its rate
static bool s_paused;
static bool s_sounding;  // the speaker has been given audio since it last played out
static bool s_overflowed;  // and some was lost: said once
static size_t s_most;      // the most it held meanwhile, in bytes
// What was put in, and what of it was played or dropped, in µs from the start: the rest is
// left to play (audio_left_us). In time, not bytes, as the pieces each have their rate.
static int64_t s_in_us, s_out_us;
static int16_t s_step[MOST_RATE * STEP_MS / 1000];  // the player's

static void put(const void *data, size_t bytes) {
    size_t at = s_in % QUEUED_BYTES;
    size_t first = bytes < QUEUED_BYTES - at ? bytes : QUEUED_BYTES - at;
    memcpy(s_queue + at, data, first);
    memcpy(s_queue, (const uint8_t *)data + first, bytes - first);
    s_in += bytes;
}

static void take(void *data, size_t bytes) {
    size_t at = s_out % QUEUED_BYTES;
    size_t first = bytes < QUEUED_BYTES - at ? bytes : QUEUED_BYTES - at;
    memcpy(data, s_queue + at, first);
    memcpy((uint8_t *)data + first, s_queue, bytes - first);
    s_out += bytes;
}

static void play(void *arg) {
    (void)arg;
    for (;;) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        size_t samples = 0;
        int rate = s_rate;
        if (!s_paused) {
            if (!s_left && s_in != s_out) {
                piece_t piece;
                take(&piece, sizeof(piece));
                s_left = piece.bytes;
                s_rate = piece.rate;
            }
            if (s_left) {
                rate = s_rate;
                samples = (size_t)rate * STEP_MS / 1000;
                if (samples > s_left / 2) {
                    samples = s_left / 2;
                }
                take(s_step, samples * 2);
                s_left -= samples * 2;
                s_sounding = true;
                // Counted as it is taken, as audio_stop counts what it drops: a step, 40 ms,
                // ahead of the speaker.
                s_out_us += (int64_t)samples * 1000000 / rate;
                if (s_in == s_out && !s_left) {
                    s_out_us = s_in_us;  // what each piece rounded off
                }
            }
        }
        // Played out when nothing is left, paused or not: a pause holds up the end of a
        // reply only while some of it is still to be said.
        bool ran_dry = !samples && s_sounding && s_in == s_out && !s_left;
        xSemaphoreGive(s_lock);
        if (samples) {
            sound_play(s_step, samples, rate);
        } else if (ran_dry) {
            sound_played_out();
            xSemaphoreTake(s_lock, portMAX_DELAY);
            size_t most = 0;
            if (s_in == s_out && !s_left) {  // and nothing came meanwhile
                most = s_most;
                s_sounding = false;
                s_overflowed = false;
                s_most = 0;
            }
            xSemaphoreGive(s_lock);
            if (most) {
                ESP_LOGI(TAG, "at most %.1f s of it waited to be played, of %.0f s the queue "
                         "holds", (double)most / 2 / rate, (double)QUEUED_BYTES / 2 / rate);
            }
        } else {
            ulTaskNotifyTake(pdTRUE, portMAX_DELAY);  // until there is more, or a resume
        }
    }
}

static void hear(void *arg) {
    (void)arg;
    bool behind = false;
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);  // until audio_listen, once Hobo is there
    for (;;) {
        sound_listen(s_frame);
        // The bindle has fallen behind: the frame is dropped, as the microphone cannot wait.
        bool kept = xQueueSend(s_frames, s_frame, 0) == pdTRUE;
        if (!kept && !behind) {
            ESP_LOGW(TAG, "the bindle is not taking what the microphone hears: dropping it");
        }
        behind = !kept;
        xTaskNotifyGive(s_listener);
    }
}

void audio_start(const settings_t *s) {
    s_queue = heap_caps_malloc(QUEUED_BYTES, MALLOC_CAP_SPIRAM);
    if (!s_queue) {
        ESP_LOGE(TAG, "no PSRAM for the speaker's queue");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_lock = xSemaphoreCreateMutexStatic(&s_lock_storage);
    s_frames = xQueueCreateStatic(FRAMES_KEPT, sizeof(s_frame), s_frames_storage,
                                  &s_frames_queue);
    sound_start(s);
    // Both tasks now, the microphone's to wait for audio_listen: what they take is had at
    // startup, as the rest is.
    if (xTaskCreate(play, "speaker", TASK_STACK, NULL, TASK_PRIORITY, &s_player) != pdPASS
        || xTaskCreate(hear, "microphone", HEAR_STACK, NULL, TASK_PRIORITY, &s_hearer) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the speaker's task and the microphone's");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
}

void audio_listen(TaskHandle_t listener) {
    s_listener = listener;
    xTaskNotifyGive(s_hearer);
}

bool audio_heard(int16_t frame[MIC_FRAME_SAMPLES]) {
    return xQueueReceive(s_frames, frame, 0) == pdTRUE;
}

bool audio_can_play(int rate) {
    // At least a sample a step, or the speaker would never get to the end of it.
    return rate >= 1000 / STEP_MS && rate <= MOST_RATE;
}

void audio_play(const void *pcm, size_t bytes, int rate) {
    const uint8_t *data = pcm;
    if (!bytes) {
        return;
    }
    if (!audio_can_play(rate)) {
        ESP_LOGW(TAG, "cannot play audio at %d Hz", rate);
        return;
    }
    size_t whole = bytes & ~(size_t)1;  // a byte over would be half a sample
    if (!whole) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (QUEUED_BYTES - (s_in - s_out) < sizeof(piece_t) + whole) {
        if (!s_overflowed) {
            ESP_LOGW(TAG, "the speaker's queue is full: the rest of this is lost");
        }
        s_overflowed = true;
    } else {
        piece_t piece = {.rate = rate, .bytes = whole};
        put(&piece, sizeof(piece));
        put(data, whole);
        s_in_us += (int64_t)(whole / 2) * 1000000 / rate;
        if (s_in - s_out > s_most) {
            s_most = s_in - s_out;
        }
    }
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_player);
}

int64_t audio_left_us(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    int64_t left = s_in_us - s_out_us;
    xSemaphoreGive(s_lock);
    return left > 0 ? left : 0;
}

bool audio_playing(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    bool playing = s_in != s_out || s_left || s_sounding;
    xSemaphoreGive(s_lock);
    return playing;
}

void audio_stop(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_out = s_in;
    s_left = 0;
    s_out_us = s_in_us;
    s_paused = false;
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_player);
}

void audio_pause(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_paused = true;
    xSemaphoreGive(s_lock);
}

void audio_resume(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_paused = false;
    xSemaphoreGive(s_lock);
    xTaskNotifyGive(s_player);
}
