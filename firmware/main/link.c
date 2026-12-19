#include "link.h"

#include <string.h>

#include "cJSON.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_websocket_client.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define MIC_FRAME_SAMPLES 1280  // 80 ms at 16 kHz: protocol.MIC_FRAME_SAMPLES

#define READY BIT0        // Hobo answered hello
#define TURNED_AWAY BIT1  // with an error, before it was ready: the token is wrong
#define HEARD BIT2        // listening_end: the command is complete
#define TURN_OVER BIT3    // speak_end or idle

static const char *TAG = "link";
static const settings_t *s_settings;
static esp_websocket_client_handle_t s_client;
static EventGroupHandle_t s_events;
static int s_turn;         // the current turn's number; 0 before the first
static char s_text[4096];  // a text message as it comes, in pieces if it is long
static size_t s_speech;    // bytes of the reply so far
static int s_rate;         // and its rate
// When Hobo said it had heard the command out, and when the reply's first audio came, in
// microseconds since the start: how long Hobo takes, as the bindle sees it.
static int64_t s_heard_at, s_reply_at;

static void send_json(cJSON *message) {
    char *text = cJSON_PrintUnformatted(message);
    esp_websocket_client_send_text(s_client, text, strlen(text), portMAX_DELAY);
    cJSON_free(text);
    cJSON_Delete(message);
}

static void hello(void) {
    cJSON *m = cJSON_CreateObject();
    cJSON_AddStringToObject(m, "type", "hello");
    cJSON_AddStringToObject(m, "id", s_settings->id);
    cJSON_AddStringToObject(m, "token", s_settings->token);
    if (s_settings->room[0]) {
        cJSON_AddStringToObject(m, "room", s_settings->room);
    }
    send_json(m);
}

static const char *field(const cJSON *m, const char *name) {
    const cJSON *f = cJSON_GetObjectItem(m, name);
    return cJSON_IsString(f) ? f->valuestring : "";
}

static void on_message(const char *text) {
    cJSON *m = cJSON_Parse(text);
    const char *kind = field(m, "type");
    const cJSON *turn = cJSON_GetObjectItem(m, "turn");
    if (!kind[0]) {
        ESP_LOGW(TAG, "not a protocol message: %.80s", text);
    } else if (cJSON_IsNumber(turn) && turn->valueint != s_turn) {
        // What is left of an earlier turn is dropped. What has no turn (a timer) is not.
    } else if (!strcmp(kind, "ready")) {
        ESP_LOGI(TAG, "Hobo is ready");
        xEventGroupSetBits(s_events, READY);
    } else if (!strcmp(kind, "error")) {
        ESP_LOGE(TAG, "Hobo: %s", field(m, "message"));
        if (!(xEventGroupGetBits(s_events) & READY)) {
            xEventGroupSetBits(s_events, TURNED_AWAY);
        }
    } else if (!strcmp(kind, "listening_end")) {
        s_heard_at = esp_timer_get_time();
        xEventGroupSetBits(s_events, HEARD);
    } else if (!strcmp(kind, "transcript")) {
        ESP_LOGI(TAG, "heard: %s", field(m, "text"));
    } else if (!strcmp(kind, "speak_start")) {
        const cJSON *rate = cJSON_GetObjectItem(m, "rate");
        s_rate = cJSON_IsNumber(rate) ? rate->valueint : 0;
        s_speech = 0;
    } else if (!strcmp(kind, "speak_end")) {
        ESP_LOGI(TAG, "a reply of %.1f s at %d Hz, for a speaker it has not got yet; it began "
                 "%d ms after listening_end", s_rate ? s_speech / 2.0 / s_rate : 0.0, s_rate,
                 (int)((s_reply_at - s_heard_at) / 1000));
        xEventGroupSetBits(s_events, TURN_OVER);
    } else if (!strcmp(kind, "idle")) {
        xEventGroupSetBits(s_events, TURN_OVER);
    } else {
        ESP_LOGI(TAG, "%s: not handled yet", kind);  // stop, pause, resume, look
    }
    cJSON_Delete(m);
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *event) {
    const esp_websocket_event_data_t *data = event;
    switch (id) {
    case WEBSOCKET_EVENT_CONNECTED:
        ESP_LOGI(TAG, "connected to %s", s_settings->hobo_url);
        hello();
        break;
    case WEBSOCKET_EVENT_DISCONNECTED:
        ESP_LOGW(TAG, "not connected to Hobo: trying again");
        xEventGroupClearBits(s_events, READY);
        break;
    case WEBSOCKET_EVENT_ERROR:
        if (data->error_handle.esp_tls_cert_verify_flags) {
            ESP_LOGE(TAG, "Hobo's certificate is not one its hobo-ca.pem vouches for, or "
                     "not for this address: set the board up again with hobo-board-setup");
        }
        break;
    case WEBSOCKET_EVENT_DATA:
        if (data->op_code == WS_TRANSPORT_OPCODES_TEXT) {
            if (data->payload_len >= sizeof(s_text)) {
                ESP_LOGW(TAG, "a message too long to read, %d bytes", data->payload_len);
                break;
            }
            memcpy(s_text + data->payload_offset, data->data_ptr, data->data_len);
            if (data->payload_offset + data->data_len == data->payload_len) {
                s_text[data->payload_len] = '\0';
                on_message(s_text);
            }
        } else if (data->op_code == WS_TRANSPORT_OPCODES_BINARY) {
            if (s_reply_at < s_heard_at) {  // the first of this turn's reply
                s_reply_at = esp_timer_get_time();
            }
            s_speech += data->data_len;  // the reply, to be played once there is a speaker
        }
        break;
    default:
        break;
    }
}

#if CONFIG_BINDLE_RECORDED_COMMAND

extern const uint8_t command_start[] asm("_binary_command_pcm_start");
extern const uint8_t command_end[] asm("_binary_command_pcm_end");

// One turn, as if the wake word had been said: the command, then quiet, a frame every
// 80 ms as the microphone would send them, until Hobo has heard it whole.
static void send_recorded(void) {
    static const int16_t quiet[MIC_FRAME_SAMPLES];
    // Every frame a whole one, as the microphone's are, the last filled out with quiet:
    // Hobo hears a command end by the quiet after it, counted in samples, and a short
    // frame would leave it a frame behind.
    static int16_t last[MIC_FRAME_SAMPLES];
    const size_t whole = command_end - command_start;
    s_turn++;
    xEventGroupClearBits(s_events, HEARD | TURN_OVER);
    cJSON *wake = cJSON_CreateObject();
    cJSON_AddStringToObject(wake, "type", "wake");
    cJSON_AddNumberToObject(wake, "turn", s_turn);
    send_json(wake);
    ESP_LOGI(TAG, "turn %d: a recorded \"What time is it?\"", s_turn);
    TickType_t at = xTaskGetTickCount();
    int64_t said_at = 0;  // when the last of the command went
    for (size_t sent = 0, frames = 0; frames < 10000 / 80; frames++) {  // 10 s at most
        if (xEventGroupGetBits(s_events) & HEARD) {
            break;
        }
        const uint8_t *frame = (const uint8_t *)quiet;
        if (sent + sizeof(quiet) <= whole) {
            frame = command_start + sent;
            sent += sizeof(quiet);
        } else if (sent < whole) {
            memcpy(last, command_start + sent, whole - sent);
            frame = (const uint8_t *)last;
            sent = whole;
        }
        esp_websocket_client_send_bin(s_client, (const char *)frame, sizeof(quiet),
                                      portMAX_DELAY);
        if (sent == whole && !said_at) {
            said_at = esp_timer_get_time();
        }
        vTaskDelayUntil(&at, pdMS_TO_TICKS(80));
    }
    if (xEventGroupWaitBits(s_events, TURN_OVER, pdFALSE, pdTRUE, pdMS_TO_TICKS(30000))
        & TURN_OVER && s_reply_at > said_at) {
        // What a person would wait, but for the speaker: from the end of what they said.
        ESP_LOGI(TAG, "after the command: listening_end at %d ms, the reply at %d ms",
                 (int)((s_heard_at - said_at) / 1000), (int)((s_reply_at - said_at) / 1000));
    }
}

#endif

void link_run(const settings_t *s) {
    s_settings = s;
    s_events = xEventGroupCreate();
    // Hobo refuses a connection with an Origin header, as a browser's page would send:
    // this client sends none.
    esp_websocket_client_config_t config = {
        .uri = s->hobo_url,
        .cert_pem = s->ca,  // Hobo's certificate is checked by this, and its name or address
        .buffer_size = sizeof(s_text),
        .task_stack = 8192,  // the TLS handshake runs in its task
        .reconnect_timeout_ms = 5000,
        .network_timeout_ms = 10000,
    };
    s_client = esp_websocket_client_init(&config);
    esp_websocket_register_events(s_client, WEBSOCKET_EVENT_ANY, on_event, NULL);
    esp_websocket_client_start(s_client);
    for (bool sent = false;;) {
        EventBits_t bits = xEventGroupWaitBits(s_events, READY | TURNED_AWAY, pdFALSE, pdFALSE,
                                               portMAX_DELAY);
        if (bits & TURNED_AWAY) {
            esp_websocket_client_stop(s_client);
            ESP_LOGE(TAG, "turned away: Hobo's token is not this one. Set the board up "
                     "again with hobo-board-setup");
            return;
        }
#if CONFIG_BINDLE_RECORDED_COMMAND
        if (!sent) {
            sent = true;
            send_recorded();
        }
#endif
        vTaskDelay(pdMS_TO_TICKS(1000));  // nothing more until there is a microphone
    }
}
