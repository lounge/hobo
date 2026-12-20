#include "link.h"

#include <string.h>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_websocket_client.h"
#include "freertos/message_buffer.h"
#include "sdkconfig.h"
#include "wake_word.h"

#if !CONFIG_ESP_WS_CLIENT_SEPARATE_TX_LOCK
#error "The WebSocket's own lock for sending is off: firmware/sdkconfig was made before \
sdkconfig.defaults turned it on, and ESP-IDF keeps what it says. Delete it and build again."
#endif

// What has come from Hobo and the bindle has not yet taken, in PSRAM. The bindle takes it at
// once, but for what it sends meanwhile: a reply comes faster than it is said.
#define INBOX_BYTES (64 * 1024)
// How long the WebSocket's task waits for room in it, and the bindle to send: past that,
// something is wrong with the link, and it is better lost than waited for.
#define WAIT pdMS_TO_TICKS(2000)

static const char *TAG = "link";
static const settings_t *s_settings;
static TaskHandle_t s_listener;
static esp_websocket_client_handle_t s_client;
static MessageBufferHandle_t s_inbox;
static StaticMessageBuffer_t s_inbox_buffer;
// The WebSocket's task's, and the bindle's: a message's kind, then what it holds.
static uint8_t s_putting[1 + LINK_MOST];
static uint8_t s_taking[1 + LINK_MOST];
static char s_text[LINK_MOST + 1];  // a message as it comes, in pieces if it is long

static void hand_on(link_kind_t kind, const void *data, size_t length) {
    s_putting[0] = kind;
    if (length) {
        memcpy(s_putting + 1, data, length);
    }
    if (xMessageBufferSend(s_inbox, s_putting, 1 + length, WAIT) == 0) {
        ESP_LOGE(TAG, "the bindle is not taking what Hobo sends: some of it is lost");
    }
    xTaskNotifyGive(s_listener);
}

static void hello(void) {
    // Once per connection, and with names to be escaped: cJSON, where the bindle's own
    // messages, one per turn and frame, are written into a buffer of their own.
    cJSON *m = cJSON_CreateObject();
    cJSON_AddStringToObject(m, "type", "hello");
    cJSON_AddStringToObject(m, "id", s_settings->id);
    cJSON_AddStringToObject(m, "token", s_settings->token);
    if (s_settings->room[0]) {
        cJSON_AddStringToObject(m, "room", s_settings->room);
    }
    cJSON_AddStringToObject(m, "wake_word", wake_word_name());  // for Hobo's dashboard
    char *text = cJSON_PrintUnformatted(m);
    esp_websocket_client_send_text(s_client, text, strlen(text), WAIT);
    cJSON_free(text);
    cJSON_Delete(m);
}

// Whether the link failed on Hobo's certificate, and if so says so. The client fills in what
// TLS made of it only for an error of the network, and gives it once, to the error event or
// to the disconnection after it, whichever comes first: an error event before any such
// error carries whatever was on the stack, so that a Hobo not yet started looked like a
// certificate refused.
static void check_certificate(const esp_websocket_event_data_t *data) {
    if (data->error_handle.error_type == WEBSOCKET_ERROR_TYPE_TCP_TRANSPORT
        && data->error_handle.esp_tls_cert_verify_flags) {
        ESP_LOGE(TAG, "Hobo's certificate is not one its hobo-ca.pem vouches for, or "
                 "not for this address: set the board up again with hobo-board-setup");
    }
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *event) {
    (void)arg;
    (void)base;
    const esp_websocket_event_data_t *data = event;
    switch (id) {
    case WEBSOCKET_EVENT_CONNECTED:
        ESP_LOGI(TAG, "connected to %s", s_settings->hobo_url);
        hello();
        break;
    case WEBSOCKET_EVENT_DISCONNECTED:
        check_certificate(data);
        ESP_LOGW(TAG, "not connected to Hobo: trying again");
        hand_on(LINK_LOST, NULL, 0);
        break;
    case WEBSOCKET_EVENT_CLOSED:  // by Hobo, which closes as it stops or starts again
        ESP_LOGW(TAG, "Hobo closed the connection: trying again");
        hand_on(LINK_LOST, NULL, 0);
        break;
    case WEBSOCKET_EVENT_ERROR:
        check_certificate(data);
        break;
    case WEBSOCKET_EVENT_DATA:
        if (data->op_code == WS_TRANSPORT_OPCODES_TEXT) {
            if (data->payload_len > LINK_MOST) {
                ESP_LOGW(TAG, "a message too long to read, %d bytes", data->payload_len);
                break;
            }
            memcpy(s_text + data->payload_offset, data->data_ptr, data->data_len);
            if (data->payload_offset + data->data_len == data->payload_len) {
                hand_on(LINK_MESSAGE, s_text, data->payload_len);
            }
        } else if (data->op_code == WS_TRANSPORT_OPCODES_BINARY && data->data_len > 0) {
            hand_on(LINK_AUDIO, data->data_ptr, data->data_len);
        }
        break;
    default:
        break;
    }
}

void link_start(const settings_t *s, TaskHandle_t listener) {
    s_settings = s;
    s_listener = listener;
    // The storage is one byte longer than the buffer, as FreeRTOS has it.
    uint8_t *storage = heap_caps_malloc(INBOX_BYTES + 1, MALLOC_CAP_SPIRAM);
    if (!storage) {
        ESP_LOGE(TAG, "no PSRAM for what comes from Hobo");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_inbox = xMessageBufferCreateStatic(INBOX_BYTES, storage, &s_inbox_buffer);
    // Hobo refuses a connection with an Origin header, as a browser's page would send:
    // this client sends none.
    esp_websocket_client_config_t config = {
        .uri = s->hobo_url,
        .cert_pem = s->ca,  // Hobo's certificate is checked by this, and its name or address
        .buffer_size = LINK_MOST,
        .task_stack = 8192,  // the TLS handshake runs in its task
        .reconnect_timeout_ms = 5000,
        // Also once Hobo has closed the connection, as it does when it stops or starts again,
        // or the client stops for good, and the board with it until it is started again.
        .enable_close_reconnect = true,
        .network_timeout_ms = 10000,
    };
    s_client = esp_websocket_client_init(&config);
    esp_websocket_register_events(s_client, WEBSOCKET_EVENT_ANY, on_event, NULL);
    esp_websocket_client_start(s_client);
}

bool link_receive(link_item_t *item) {
    size_t length = xMessageBufferReceive(s_inbox, s_taking, sizeof(s_taking), 0);
    if (!length) {
        return false;
    }
    item->kind = s_taking[0];
    item->length = length - 1;
    memcpy(item->data, s_taking + 1, item->length);
    item->data[item->length] = '\0';
    return true;
}

bool link_send(const char *message) {
    return esp_websocket_client_is_connected(s_client)
           && esp_websocket_client_send_text(s_client, message, strlen(message), WAIT) >= 0;
}

bool link_send_audio(const int16_t *pcm, size_t samples) {
    return esp_websocket_client_is_connected(s_client)
           && esp_websocket_client_send_bin(s_client, (const char *)pcm,
                                            samples * sizeof(int16_t), WAIT) >= 0;
}

void link_stop(void) {
    esp_websocket_client_stop(s_client);
}
