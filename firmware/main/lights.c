#include "lights.h"

#include <math.h>
#include <stdint.h>
#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "led_strip.h"
#include "sdkconfig.h"

#define COUNT 7
#define FRAME pdMS_TO_TICKS(33)  // about 30 a second, while they move
#define TASK_STACK 3072
// Below the sound's and the WebSocket's: a frame of light a little late is not seen, a
// frame of sound is heard.
#define TASK_PRIORITY 2
#define TURN_US (1000 * 1000LL)    // once round, while Hobo works
#define BREATH_US (2000 * 1000LL)  // in and out, while it speaks
#define PULSE_US (3000 * 1000LL)   // offline: slower, as nothing is happening

static const char *TAG = "lights";
static const char *const NAMES[] = {"idle",     "listening", "answer",  "waiting", "speaking",
                                    "held",     "trouble",   "offline", "broken"};

typedef struct {
    float r, g, b;
} colour_t;

// A WS2812's white is cold and its green strong, which these make up for. Not yet seen on
// the board's own (roadmap.md).
static const colour_t OFF = {0.0f, 0.0f, 0.0f};
static const colour_t CYAN = {0.0f, 1.0f, 1.0f};
static const colour_t VIOLET = {0.55f, 0.0f, 1.0f};
static const colour_t WHITE = {1.0f, 0.9f, 0.8f};
static const colour_t AMBER = {1.0f, 0.35f, 0.0f};
static const colour_t RED = {1.0f, 0.0f, 0.0f};

static float s_bright;   // 0 to 1, as the settings say
static int s_shown = -1;  // what lights_show was last told; in its caller's task
static TaskHandle_t s_task;
static led_strip_handle_t s_strip;  // NULL: none, and what they show is only logged
// What the lights are showing; in their task. Unknown at first: they keep what they showed
// through a restart of the board, which they are not part of, so the first frame is drawn.
static uint8_t s_drawn[COUNT][3];
static bool s_failing;  // the last frame could not be drawn: said once, not 30 times a second

static colour_t colour(lights_t what) {
    switch (what) {
    case LIGHTS_LISTENING:
    case LIGHTS_WAITING:
        return CYAN;
    case LIGHTS_ANSWER:
        return VIOLET;
    case LIGHTS_SPEAKING:
    case LIGHTS_HELD:
        return WHITE;
    case LIGHTS_TROUBLE:
    case LIGHTS_OFFLINE:
        return AMBER;
    case LIGHTS_BROKEN:
        return RED;
    default:
        return OFF;
    }
}

static bool moves(lights_t what) {
    return what == LIGHTS_WAITING || what == LIGHTS_SPEAKING || what == LIGHTS_OFFLINE;
}

// From `high` down to `low` and back, once every `period`.
static float breathe(int64_t us, int64_t period, float low, float high) {
    float phase = (float)(us % period) / (float)period;
    return low + (high - low) * (0.5f + 0.5f * cosf(2.0f * (float)M_PI * phase));
}

// How lit light `i` is, 0 to 1, `us` into showing `what`.
static float level(lights_t what, int i, int64_t us) {
    switch (what) {
    case LIGHTS_IDLE:
        return 0.0f;
    case LIGHTS_WAITING: {
        // How many lights behind the one going round this one is: the three behind it
        // fade out after it, and the rest glow, so that the ring is seen to be on.
        float head = (float)(us % TURN_US) / (float)TURN_US * COUNT;
        float behind = fmodf(head - (float)i + COUNT, COUNT);
        return fmaxf(0.1f, 1.0f - behind / 3.0f);
    }
    case LIGHTS_SPEAKING:
        return breathe(us, BREATH_US, 0.45f, 1.0f);
    case LIGHTS_HELD:
        return 0.35f;
    case LIGHTS_OFFLINE:
        return breathe(us, PULSE_US, 0.15f, 0.7f);
    default:
        return 1.0f;
    }
}

// Show `what` as it is `us` after it began, if that changes a light.
static void draw(lights_t what, int64_t us) {
    colour_t c = colour(what);
    uint8_t pixels[COUNT][3];
    for (int i = 0; i < COUNT; i++) {
        // Squared: what the eye sees as half as bright is about a quarter of the light.
        float on = s_bright * level(what, i, us);
        on *= on;
        pixels[i][0] = (uint8_t)lroundf(255.0f * c.r * on);
        pixels[i][1] = (uint8_t)lroundf(255.0f * c.g * on);
        pixels[i][2] = (uint8_t)lroundf(255.0f * c.b * on);
    }
    if (!memcmp(pixels, s_drawn, sizeof(pixels))) {
        return;
    }
    esp_err_t err = ESP_OK;
    if (s_strip) {
        for (int i = 0; i < COUNT && err == ESP_OK; i++) {
            err = led_strip_set_pixel(s_strip, i, pixels[i][0], pixels[i][1], pixels[i][2]);
        }
        // Waits while the frame goes out: under a millisecond.
        err = err == ESP_OK ? led_strip_refresh(s_strip) : err;
    }
    if (err == ESP_OK) {
        memcpy(s_drawn, pixels, sizeof(pixels));
    } else if (!s_failing) {
        ESP_LOGW(TAG, "could not be lit: %s", esp_err_to_name(err));
    }
    s_failing = err != ESP_OK;
}

// Waits to be told what to show: for ever while it stands still, a frame while it moves.
// Also with no lights to show it on, so that what it takes is the same as on a board.
static void run(void *arg) {
    (void)arg;
    lights_t what = LIGHTS_IDLE;
    int64_t since = esp_timer_get_time();
    for (;;) {
        uint32_t told;
        if (xTaskNotifyWait(0, 0, &told, moves(what) ? FRAME : portMAX_DELAY) == pdTRUE) {
            what = (lights_t)told;
            since = esp_timer_get_time();
        }
        draw(what, esp_timer_get_time() - since);
    }
}

void lights_start(int percent, const char *order) {
    s_bright = (float)percent / 100.0f;
    memset(s_drawn, 0xff, sizeof(s_drawn));
    if (CONFIG_BINDLE_LIGHTS_GPIO < 0) {
        ESP_LOGI(TAG, "none: what they would show is only logged");
    } else {
        // Where each colour goes in what a light is sent: `order` is R, G and B, each once
        // (settings.c).
        led_color_component_format_t colours = {.format = {
            .r_pos = (uint32_t)(strchr(order, 'R') - order),
            .g_pos = (uint32_t)(strchr(order, 'G') - order),
            .b_pos = (uint32_t)(strchr(order, 'B') - order),
            .w_pos = 3,  // none
            .bytes_per_color = 1,
            .num_components = 3,
        }};
        led_strip_config_t strip = {
            .strip_gpio_num = CONFIG_BINDLE_LIGHTS_GPIO,
            .max_leds = COUNT,
            .led_model = LED_MODEL_WS2812,
            .color_component_format = colours,
        };
        led_strip_rmt_config_t rmt = {0};  // led_strip's own: 10 MHz, no DMA
        esp_err_t err = led_strip_new_rmt_device(&strip, &rmt, &s_strip);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "the ring of lights cannot be lit: %s", esp_err_to_name(err));
            s_strip = NULL;
        }
    }
    // As for lights that cannot be lit, the bindle goes on without.
    if (xTaskCreate(run, "lights", TASK_STACK, NULL, TASK_PRIORITY, &s_task) != pdPASS) {
        ESP_LOGE(TAG, "no memory for their task: what they would show is only logged");
        s_task = NULL;
    }
}

void lights_show(lights_t what) {
    if ((int)what == s_shown) {
        return;
    }
    s_shown = what;
    ESP_LOGI(TAG, "%s", NAMES[what]);
    if (s_task) {
        xTaskNotify(s_task, what, eSetValueWithOverwrite);
    }
}
