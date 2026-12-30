// Stand-ins for the board's microphone and speaker (sound.h): QEMU has neither, and on a
// board they try the rest without its sound (menuconfig). What bindle --wav-in, and the rig
// in packages/bindle/tests, are to the Python bindle.
//
// The microphone hears what is typed on the console, a line at a time, and quiet otherwise:
//   wake  "Hey Hobo" (wake.pcm), and then the recorded command (command.pcm)
//   say   the recorded command alone: the answer to a question, or words over a reply
// Both are in Hobo's voice, and the real wake word (wake_word.cc) is to hear the first. The
// command is "What time is it?"; what Hobo makes of it is up to Hobo, so a test can have it
// heard as anything. The speaker plays nothing, but takes as long as it would to play it,
// and says how much it played. Its microphone never hears it: it cancels echo, as the board
// is to.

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

static const char *TAG = "stand-in";

typedef enum { SAY_WAKE, SAY_COMMAND } said_t;

extern const uint8_t wake_start[] asm("_binary_wake_pcm_start");
extern const uint8_t wake_end[] asm("_binary_wake_pcm_end");
extern const uint8_t command_start[] asm("_binary_command_pcm_start");
extern const uint8_t command_end[] asm("_binary_command_pcm_end");

static QueueHandle_t s_to_say;  // what was typed, to be said in turn
static StaticQueue_t s_to_say_queue;
static uint8_t s_to_say_storage[4 * sizeof(said_t)];
// What is left to say: of "Hey Hobo" and then the command, or the command alone, as one
// stream of samples, as a person says them. NULL when nothing is said.
static const uint8_t *s_saying;
static const uint8_t *s_said;    // the end of what s_saying is in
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

void sound_start(const settings_t *s) {
    (void)s;  // a stand-in has no gains or volume
    s_to_say = xQueueCreateStatic(sizeof(s_to_say_storage) / sizeof(said_t), sizeof(said_t),
                                  s_to_say_storage, &s_to_say_queue);
#if CONFIG_BINDLE_RECORDED_COMMAND
    said_t said = SAY_WAKE;
    xQueueSend(s_to_say, &said, 0);
#endif
#if CONFIG_ESP_CONSOLE_UART
    // What is typed goes to the console's UART, which the log goes out of too.
    ESP_ERROR_CHECK(uart_driver_install(CONFIG_ESP_CONSOLE_UART_NUM, 256, 0, 0, NULL, 0));
    if (xTaskCreate(console, "console", 3072, NULL, 2, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the console's task, which the microphone hears");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
#endif
}

void sound_listen(int16_t frame[MIC_FRAME_SAMPLES]) {
    if (!s_heard_at) {
        s_heard_at = xTaskGetTickCount();
    }
    vTaskDelayUntil(&s_heard_at, pdMS_TO_TICKS(80));  // a microphone's pace
    said_t said;
    if (!s_saying && xQueueReceive(s_to_say, &said, 0) == pdTRUE) {
        ESP_LOGI(TAG, "hears %s", said == SAY_WAKE ? "\"Hey Hobo\" and the command"
                                                   : "the command");
        s_saying = said == SAY_WAKE ? wake_start : command_start;
        s_said = said == SAY_WAKE ? wake_end : command_end;
    }
    // Every frame a whole one, as the microphone's are, the last filled out with quiet:
    // Hobo hears a command end by the quiet after it, counted in samples, and a short frame
    // would leave it a frame behind.
    memset(frame, 0, MIC_FRAME_BYTES);
    for (size_t filled = 0; s_saying && filled < MIC_FRAME_BYTES;) {
        size_t left = s_said - s_saying;
        size_t taken = left < MIC_FRAME_BYTES - filled ? left : MIC_FRAME_BYTES - filled;
        memcpy((uint8_t *)frame + filled, s_saying, taken);
        filled += taken;
        s_saying += taken;
        if (s_saying < s_said) {
            continue;
        }
        if (s_said == wake_end) {
            s_saying = command_start;  // straight on, as one breath
            s_said = command_end;
        } else {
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
