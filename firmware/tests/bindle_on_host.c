// The board's turns (main/bindle.c) built for this machine by test_firmware_on_host.py, with
// stand-ins here for what it takes of the rest of the firmware (the link, the sound, the
// wake word, the lights) and of ESP-IDF (on_host/): to take the protocol's turns
// (`protocol.cases`) in milliseconds, where under QEMU they take minutes.
//
// The test says what happens, a line at a time on stdin, and each line is one time round the
// bindle's loop (bindle_run), which waits for it where the board waits for something to do:
//
//   message JSON   Hobo sends this message
//   audio BYTES    Hobo sends this many bytes of a reply's audio, in pieces as link.c hands
//                  them on
//   lost 0|1       the link is lost; 1: on Hobo's certificate
//   wake           the microphone's next frame ends in the wake word
//   tick           the time the bindle waits at most for something to do passes
//                  (LOOK_EVERY): the speaker plays for that long, and the microphone hears
//                  a frame every 80 ms
//
// Time passes only then. What the bindle does comes out on stdout, a line each: its log as
// the board's (`bindle: listening`), what it sends (`sends: JSON`), and what the lights show
// (`lights: N`, lights_t's number). A line of "." says that the line taken has been done.
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "audio.h"
#include "bindle.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "lights.h"
#include "link.h"
#include "update.h"
#include "wake_word.h"

#define FRAME_US (MIC_FRAME_SAMPLES * 1000000LL / MIC_RATE)
#define MOST_ITEMS 8
#define MOST_FRAMES 8

static int64_t s_now = 1000000;  // µs: not 0, which bindle.c's times start at
static int64_t s_heard_at = 1000000;  // when the microphone last heard a frame
static link_item_t s_items[MOST_ITEMS];
static int s_items_in, s_items_out;
static bool s_frames[MOST_FRAMES];  // whether each frame heard ends in the wake word
static int s_frames_in, s_frames_out;
static int64_t s_left_us;  // the speaker's, still to play
static bool s_paused;
static int s_shown = -1;
static struct host_task {
    int unused;
} s_task;

void host_log(char level, const char *tag, const char *format, ...) {
    va_list args;
    va_start(args, format);
    printf("%c %s: ", level, tag);
    vprintf(format, args);
    putchar('\n');
    va_end(args);
}

static link_item_t *next_item(link_kind_t kind) {
    if (s_items_in - s_items_out == MOST_ITEMS) {
        printf("too much at once for the stand-in link\n");
        exit(2);
    }
    link_item_t *item = &s_items[s_items_in++ % MOST_ITEMS];
    item->kind = kind;
    return item;
}

static void hear(bool wake) {
    if (s_frames_in - s_frames_out < MOST_FRAMES) {  // as audio.c, which drops what is not taken
        s_frames[s_frames_in++ % MOST_FRAMES] = wake;
    }
}

// Pass `us` of the test's time: the speaker plays on, and the microphone hears.
static void pass(int64_t us) {
    s_now += us;
    if (!s_paused) {
        s_left_us = s_left_us > us ? s_left_us - us : 0;
    }
    for (; s_now - s_heard_at >= FRAME_US; s_heard_at += FRAME_US) {
        hear(false);
    }
}

// Take the next line the test says, waiting for which the bindle would wait for `wait` at most.
static void take(TickType_t wait) {
    static char line[2 * LINK_MOST];
    printf(".\n");
    fflush(stdout);
    if (!fgets(line, sizeof(line), stdin)) {
        exit(0);  // the test is done with it
    }
    line[strcspn(line, "\n")] = '\0';
    if (!strncmp(line, "message ", 8)) {
        link_item_t *item = next_item(LINK_MESSAGE);
        item->length = strlen(line + 8);
        if (item->length > LINK_MOST) {
            printf("longer than the link takes\n");
            exit(2);
        }
        memcpy(item->data, line + 8, item->length + 1);
    } else if (!strncmp(line, "audio ", 6)) {
        for (long left = atol(line + 6); left > 0;) {
            link_item_t *item = next_item(LINK_AUDIO);
            item->length = left < LINK_MOST ? (size_t)left : LINK_MOST;
            memset(item->data, 0, item->length);
            left -= (long)item->length;
        }
    } else if (!strncmp(line, "lost ", 5)) {
        link_item_t *item = next_item(LINK_LOST);
        item->length = 1;
        item->data[0] = (char)(line[5] == '1');
    } else if (!strcmp(line, "wake")) {
        hear(true);
    } else if (!strcmp(line, "tick")) {
        pass(wait * 1000LL);  // a tick is a millisecond (on_host/freertos/FreeRTOS.h)
    } else {
        printf("not something the test can say: %s\n", line);
        exit(2);
    }
}

// FreeRTOS: the bindle's one task.

uint32_t ulTaskNotifyTake(BaseType_t clear, TickType_t wait) {
    (void)clear;
    take(wait);
    return 1;
}

TaskHandle_t xTaskGetCurrentTaskHandle(void) {
    return &s_task;
}

TaskHandle_t xTaskGetHandle(const char *name) {
    (void)name;
    return NULL;
}

UBaseType_t uxTaskGetStackHighWaterMark(TaskHandle_t task) {
    (void)task;
    return 0;
}

void vTaskSuspend(TaskHandle_t task) {
    (void)task;
    printf("suspended\n.\n");
    exit(0);
}

// ESP-IDF.

int64_t esp_timer_get_time(void) {
    return s_now;
}

void *heap_caps_malloc(size_t size, uint32_t caps) {
    (void)caps;
    return malloc(size);
}

size_t heap_caps_get_free_size(uint32_t caps) {
    (void)caps;
    return 0;
}

size_t heap_caps_get_minimum_free_size(uint32_t caps) {
    (void)caps;
    return 0;
}

const esp_partition_t *esp_partition_find_first(esp_partition_type_t type,
                                                esp_partition_subtype_t subtype,
                                                const char *label) {
    (void)type;
    (void)subtype;
    (void)label;
    return NULL;
}

esp_err_t esp_partition_read(const esp_partition_t *partition, size_t offset, void *dst,
                             size_t size) {
    (void)partition;
    (void)offset;
    (void)dst;
    (void)size;
    return ESP_FAIL;
}

esp_err_t esp_partition_mmap(const esp_partition_t *partition, size_t offset, size_t size,
                             esp_partition_mmap_memory_t memory, const void **out_ptr,
                             esp_partition_mmap_handle_t *out_handle) {
    (void)partition;
    (void)offset;
    (void)size;
    (void)memory;
    (void)out_ptr;
    (void)out_handle;
    return ESP_FAIL;
}

// The link (link.h).

bool link_start(const settings_t *s, TaskHandle_t listener) {
    (void)s;
    (void)listener;
    return true;
}

bool link_receive(link_item_t *item) {
    if (s_items_in == s_items_out) {
        return false;
    }
    *item = s_items[s_items_out++ % MOST_ITEMS];
    return true;
}

bool link_send(const char *message) {
    printf("sends: %s\n", message);
    return true;
}

bool link_send_audio(const int16_t *pcm, size_t samples) {
    (void)pcm;
    (void)samples;
    return true;
}

void link_stop(void) {
    printf("link: stopped\n");
}

// Updates (update.h): what the bindle asks of them.

void update_kept(void) {
}

void update_failed(void) {
    printf("update: given up\n");
}

void update_run(const settings_t *s, const char *path) {
    (void)s;
    printf("update: fetching %s\n", path);
}

// The sound (audio.h, sound.h): a speaker that plays in the test's time.

void audio_start(const settings_t *s) {
    (void)s;
}

void audio_listen(TaskHandle_t listener) {
    (void)listener;
}

bool audio_heard(int16_t frame[MIC_FRAME_SAMPLES]) {
    if (s_frames_in == s_frames_out) {
        return false;
    }
    memset(frame, 0, MIC_FRAME_BYTES);
    frame[0] = s_frames[s_frames_out++ % MOST_FRAMES];
    return true;
}

bool audio_can_play(int rate) {
    return rate >= 25 && rate <= 48000;  // as audio.c's: a sample a step, and its MOST_RATE
}

void audio_play(const void *pcm, size_t bytes, int rate) {
    (void)pcm;
    if (audio_can_play(rate)) {
        s_left_us += (int64_t)(bytes / 2) * 1000000 / rate;
    }
}

bool audio_playing(void) {
    return s_left_us > 0;
}

int64_t audio_left_us(void) {
    return s_left_us;
}

void audio_stop(void) {
    s_left_us = 0;
    s_paused = false;
}

void audio_pause(void) {
    s_paused = true;
}

void audio_resume(void) {
    s_paused = false;
}

bool sound_cancels_echo(void) {
    return true;  // as the stand-in under QEMU
}

// The wake word (wake_word.h): heard where the test says.

void wake_word_start(void) {
}

bool wake_word_heard(const int16_t frame[MIC_FRAME_SAMPLES]) {
    return frame[0];
}

void wake_word_reset(void) {
}

// The lights (lights.h).

void lights_show(lights_t what) {
    if ((int)what != s_shown) {
        s_shown = what;
        printf("lights: %d\n", what);
    }
}

int main(void) {
    static settings_t settings;
    bindle_run(&settings);
}
