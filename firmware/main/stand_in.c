// Stand-ins for the board's microphone, speaker and wake word (sound.h, wake_word.h): QEMU
// has none of them, and the board's own are not read yet. What bindle --wav-in, and the
// rig in packages/bindle/tests, are to the Python bindle.
//
// The microphone hears what is typed on the console, a line at a time, and quiet otherwise:
//   wake  the wake word, and then the recorded command (command.pcm), said in one breath
//   say   the recorded command alone: the answer to a question, or words over a reply
// The command is "What time is it?" in Hobo's voice; what Hobo makes of it is up to Hobo, so
// a test can have it heard as anything. The speaker plays nothing, but takes as long as it
// would to play it, and says how much it played. Its microphone never hears it: it cancels
// echo, as the board is to.

#include <string.h>

#include "driver/uart.h"
#include "esp_err.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "sound.h"
#include "wake_word.h"

static const char *TAG = "stand-in";

// What the wake word sounds like to the stand-ins: a frame of nothing but this.
#define WAKE_LEVEL 0x2000
#define FRAME_BYTES (MIC_FRAME_SAMPLES * sizeof(int16_t))

typedef enum { SAY_WAKE, SAY_COMMAND } said_t;

extern const uint8_t command_start[] asm("_binary_command_pcm_start");
extern const uint8_t command_end[] asm("_binary_command_pcm_end");

static QueueHandle_t s_to_say;  // what was typed, to be said in turn
static StaticQueue_t s_to_say_queue;
static uint8_t s_to_say_storage[4 * sizeof(said_t)];
static bool s_waking;            // the wake word is the next frame, then the command
static const uint8_t *s_saying;  // what is left of the command; NULL when nothing is said
static TickType_t s_heard_at;    // when the microphone's last frame was due
static int64_t s_played_at;      // when the speaker will have played what it was given, µs
static size_t s_played;          // samples it has played since it last played out
static int s_rate;

#if CONFIG_ESP_CONSOLE_UART

static void console(void *arg) {
    (void)arg;
    char line[32];
    size_t length = 0;
    for (;;) {
        uint8_t c;
        if (uart_read_bytes(CONFIG_ESP_CONSOLE_UART_NUM, &c, 1, portMAX_DELAY) != 1) {
            continue;
        }
        if (c != '\r' && c != '\n') {
            if (length < sizeof(line) - 1) {
                line[length++] = (char)c;
            }
            continue;
        }
        line[length] = '\0';
        length = 0;
        said_t said;
        if (!strcmp(line, "wake")) {
            said = SAY_WAKE;
        } else if (!strcmp(line, "say")) {
            said = SAY_COMMAND;
        } else {
            if (line[0]) {
                ESP_LOGW(TAG, "\"%s\": type wake, for the wake word and the command, or say, "
                         "for the command alone", line);
            }
            continue;
        }
        if (xQueueSend(s_to_say, &said, 0) != pdTRUE) {
            ESP_LOGW(TAG, "\"%s\" is not heard: too much is still to be said", line);
        }
    }
}

#endif

void sound_start(void) {
    s_to_say = xQueueCreateStatic(sizeof(s_to_say_storage) / sizeof(said_t), sizeof(said_t),
                                  s_to_say_storage, &s_to_say_queue);
#if CONFIG_BINDLE_RECORDED_COMMAND
    said_t said = SAY_WAKE;
    xQueueSend(s_to_say, &said, 0);
#endif
#if CONFIG_ESP_CONSOLE_UART
    // What is typed goes to the console's UART, which the log goes out of too.
    ESP_ERROR_CHECK(uart_driver_install(CONFIG_ESP_CONSOLE_UART_NUM, 256, 0, 0, NULL, 0));
    xTaskCreate(console, "console", 3072, NULL, 2, NULL);
#endif
}

void sound_listen(int16_t frame[MIC_FRAME_SAMPLES]) {
    if (!s_heard_at) {
        s_heard_at = xTaskGetTickCount();
    }
    vTaskDelayUntil(&s_heard_at, pdMS_TO_TICKS(80));  // a microphone's pace
    said_t said;
    if (!s_waking && !s_saying && xQueueReceive(s_to_say, &said, 0) == pdTRUE) {
        ESP_LOGI(TAG, "heard %s", said == SAY_WAKE ? "the wake word and the command"
                                                   : "the command");
        s_waking = said == SAY_WAKE;
        s_saying = command_start;
    }
    if (s_waking) {
        for (size_t i = 0; i < MIC_FRAME_SAMPLES; i++) {
            frame[i] = WAKE_LEVEL;
        }
        s_waking = false;
        return;
    }
    // Every frame a whole one, as the microphone's are, the last filled out with quiet:
    // Hobo hears a command end by the quiet after it, counted in samples, and a short frame
    // would leave it a frame behind.
    memset(frame, 0, FRAME_BYTES);
    if (s_saying) {
        size_t left = command_end - s_saying;
        size_t taken = left < FRAME_BYTES ? left : FRAME_BYTES;
        memcpy(frame, s_saying, taken);
        s_saying += taken;
        if (s_saying == command_end) {
            ESP_LOGI(TAG, "said the command");
            s_saying = NULL;
        }
    }
}

void sound_play(const int16_t *pcm, size_t samples, int rate) {
    (void)pcm;
    int64_t now = esp_timer_get_time();
    if (s_played_at < now) {
        s_played_at = now;  // it had fallen quiet
    }
    s_played_at += (int64_t)samples * 1000000 / rate;
    s_played += samples;
    s_rate = rate;
    int64_t wait_ms = (s_played_at - now) / 1000;
    if (wait_ms > 0) {
        vTaskDelay(pdMS_TO_TICKS(wait_ms));
    }
}

void sound_played_out(void) {
    int64_t wait_ms = (s_played_at - esp_timer_get_time()) / 1000;
    if (wait_ms > 0) {
        vTaskDelay(pdMS_TO_TICKS(wait_ms));
    }
    if (s_played) {
        ESP_LOGI(TAG, "the speaker played %.2f s at %d Hz", (double)s_played / s_rate, s_rate);
    }
    s_played = 0;
}

bool sound_cancels_echo(void) {
    return true;  // it hears nothing of its speaker
}

bool wake_word_heard(const int16_t frame[MIC_FRAME_SAMPLES]) {
    for (size_t i = 0; i < MIC_FRAME_SAMPLES; i++) {
        if (frame[i] != WAKE_LEVEL) {
            return false;
        }
    }
    return true;
}

void wake_word_reset(void) {
    // It keeps nothing of what it heard.
}
