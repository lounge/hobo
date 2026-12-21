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
// How long it waits at a time for room to say that the link is lost, before it looks again
// whether the bindle has begun a send (put_in).
#define LOST_SLICE pdMS_TO_TICKS(50)
// What audio leaves free in the inbox, for the messages that come after it. While the bindle
// is in a send that the network holds up, it takes nothing, and a send can be held up for
// longer than the WebSocket's task waits for room: each write waits up to the client's
// network_timeout_ms. Past that wait, what does not fit is dropped. With nothing kept for
// them, a `speak_end` or a `stop` was dropped too, behind the reply's audio, and the bindle
// waited half a minute for a reply that had ended, or never listened for the answer. Hobo's
// messages are small, a transcript the longest: this holds dozens of them, and two of the
// longest the link takes (LINK_MOST).
#define KEPT_FOR_MESSAGES (8 * 1024)
// How long it waits at a time for that room to be left, as the bindle takes what came.
#define AUDIO_SLICE pdMS_TO_TICKS(10)
// The hello, with its id, token and room escaped: at most six bytes for each of theirs.
#define HELLO_MOST (6 * (sizeof(((settings_t *)0)->id) + sizeof(((settings_t *)0)->token) \
                         + sizeof(((settings_t *)0)->room) + 64) + 128)
// How long Hobo may leave a ping unanswered before the link is taken for lost: about as
// long as the Python bindle waits (websockets' 20 s between pings and 20 s for the answer).
// The client's own default, 120 s, left a board deaf for two minutes after Hobo went away
// without closing.
#define PONG_WAIT_S 30

static const char *TAG = "link";
static const settings_t *s_settings;
static TaskHandle_t s_listener;
static esp_websocket_client_handle_t s_client;
static MessageBufferHandle_t s_inbox;
static StaticMessageBuffer_t s_inbox_buffer;
// The WebSocket's task's, and the bindle's: a message's kind, then what it holds.
static char *s_hello;  // written once, in PSRAM: the same for every connection
static uint8_t s_putting[1 + LINK_MOST];
static uint8_t s_taking[1 + LINK_MOST];
static char s_text[LINK_MOST + 1];  // a message as it comes, in pieces if it is long
// Audio comes in pieces as the network brought it, and a sample can be split between two
// pieces of one message; never between two messages, each of which holds whole samples. The
// first byte of one so split waits here for its second. One left when its message ends, or
// the link is lost, is dropped: kept, it would put every later sample a byte out, and all
// that followed would sound as noise.
static uint8_t s_half;
static bool s_has_half;
// The connection failed on Hobo's certificate, as the next LINK_LOST is to say.
static uint8_t s_refused;
// The tick by which the bindle's task gives up the send it is in, or 0 while it is in none.
// It takes nothing from the inbox meanwhile, and a send that fails waits, to say so, for the
// lock the WebSocket's task holds while it hands on what Hobo sent, or that the link is lost:
// room in the inbox is waited for no longer than the send is given (to say the link is lost,
// not at all), or each task would wait for the other for ever.
static volatile TickType_t s_sending_until;
// That the link is lost, when there was no room in the inbox to say so: told by link_receive
// once the bindle has taken what came before it. 0 if not, else 1 + the byte LINK_LOST holds.
static volatile uint8_t s_lost;

// Whether there is room in the inbox for `length` bytes of audio, and what is kept for the
// messages after it, within `wait`: a message buffer waits for room for what is sent alone.
static bool room_for_audio(size_t length, TickType_t wait) {
    // Each item takes its length too, as FreeRTOS keeps it.
    size_t needed = sizeof(configMESSAGE_BUFFER_LENGTH_TYPE) + 1 + length + KEPT_FOR_MESSAGES;
    TickType_t start = xTaskGetTickCount();
    while (xMessageBufferSpacesAvailable(s_inbox) < needed) {
        if (xTaskGetTickCount() - start >= wait) {
            return false;
        }
        vTaskDelay(AUDIO_SLICE);
    }
    return true;
}

// Hand on what s_putting holds: its kind, then `length` bytes.
static void put_in(size_t length) {
    // That the link is lost is never dropped: the bindle would take what follows for the
    // same connection. The rest is, if the bindle does not take it in time: audio first, as
    // it leaves room for the messages (KEPT_FOR_MESSAGES).
    bool lost = s_putting[0] == LINK_LOST;
    bool audio = s_putting[0] == LINK_AUDIO;
    bool in;
    if (xTaskGetCurrentTaskHandle() == s_listener) {
        // A send of its own failed, and it alone takes from the inbox.
        in = (!audio || room_for_audio(length, 0))
             && xMessageBufferSend(s_inbox, s_putting, 1 + length, 0) != 0;
    } else if (lost) {
        // Waited for only while the bindle is in no send, looked at again a slice at a time:
        // a send it begins as this waits, and that fails, waits for the lock this task holds.
        do {
            in = xMessageBufferSend(s_inbox, s_putting, 1 + length, LOST_SLICE) != 0;
        } while (!in && !s_sending_until);
    } else {
        TickType_t wait = WAIT;
        TickType_t until = s_sending_until;
        if (until) {
            int32_t left = (int32_t)(until - xTaskGetTickCount());
            wait = left <= 0 ? 0 : (TickType_t)left < wait ? (TickType_t)left : wait;
        }
        in = audio ? room_for_audio(length, wait)
                         && xMessageBufferSend(s_inbox, s_putting, 1 + length, 0) != 0
                   : xMessageBufferSend(s_inbox, s_putting, 1 + length, wait) != 0;
    }
    if (!in) {
        if (lost) {
            s_lost = 1 + s_putting[1];
            ESP_LOGW(TAG, "the link is lost: the bindle is told once it has taken what came "
                     "before");
        } else if (audio) {
            ESP_LOGE(TAG, "the bindle is not taking what Hobo sends: some of it is lost");
        } else {
            ESP_LOGE(TAG, "the bindle is not taking what Hobo sends: a message is lost");
        }
    }
    xTaskNotifyGive(s_listener);
}

static void hand_on(link_kind_t kind, const void *data, size_t length) {
    s_putting[0] = kind;
    if (length) {
        memcpy(s_putting + 1, data, length);
    }
    put_in(length);
}

// A piece of a binary message, from `offset` in it: handed on as whole samples.
static void hand_on_audio(const uint8_t *data, size_t length, int offset) {
    if (offset == 0) {
        s_has_half = false;
    }
    size_t total = s_has_half + length;
    size_t whole = total & ~(size_t)1;  // at most LINK_MOST: a piece is no longer than that
    if (whole) {
        s_putting[0] = LINK_AUDIO;
        if (s_has_half) {
            s_putting[1] = s_half;
        }
        memcpy(s_putting + 1 + s_has_half, data, whole - s_has_half);
        put_in(whole);
    }
    s_has_half = total & 1;
    if (s_has_half) {
        s_half = data[length - 1];
    }
}

// The hello, made once at startup, with names to be escaped: by cJSON, which runs in the
// bindle's task alone (see bindle.c), where the bindle's own messages, one per turn and
// frame, are written into a buffer of their own.
static void write_hello(void) {
    s_hello = heap_caps_malloc(HELLO_MOST, MALLOC_CAP_SPIRAM);
    cJSON *m = cJSON_CreateObject();
    cJSON_AddStringToObject(m, "type", "hello");
    cJSON_AddStringToObject(m, "id", s_settings->id);
    cJSON_AddStringToObject(m, "token", s_settings->token);
    if (s_settings->room[0]) {
        cJSON_AddStringToObject(m, "room", s_settings->room);
    }
    cJSON_AddStringToObject(m, "wake_word", wake_word_name());  // for Hobo's dashboard
    cJSON_AddTrueToObject(m, "played");  // it says how its speaker gets on (bindle.c)
    bool written = s_hello && cJSON_PrintPreallocated(m, s_hello, HELLO_MOST, false);
    cJSON_Delete(m);
    if (!written) {
        ESP_LOGE(TAG, "no memory for the hello");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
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
        s_refused = 1;
    }
}

// That the link is lost, and whether on Hobo's certificate (link.h).
static void lost(void) {
    hand_on(LINK_LOST, &s_refused, 1);
    s_refused = 0;
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *event) {
    (void)arg;
    (void)base;
    const esp_websocket_event_data_t *data = event;
    switch (id) {
    case WEBSOCKET_EVENT_CONNECTED:
        ESP_LOGI(TAG, "connected to %s", s_settings->hobo_url);
        esp_websocket_client_send_text(s_client, s_hello, strlen(s_hello), WAIT);
        break;
    case WEBSOCKET_EVENT_DISCONNECTED:
        check_certificate(data);
        ESP_LOGW(TAG, "not connected to Hobo: trying again");
        lost();
        break;
    case WEBSOCKET_EVENT_CLOSED:  // by Hobo, which closes as it stops or starts again
        ESP_LOGW(TAG, "Hobo closed the connection: trying again");
        lost();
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
            hand_on_audio((const uint8_t *)data->data_ptr, data->data_len,
                          data->payload_offset);
        }
        break;
    default:
        break;
    }
}

bool link_start(const settings_t *s, TaskHandle_t listener) {
    s_settings = s;
    s_listener = listener;
    // The storage is one byte longer than the buffer, as FreeRTOS has it.
    uint8_t *storage = heap_caps_malloc(INBOX_BYTES + 1, MALLOC_CAP_SPIRAM);
    if (!storage) {
        ESP_LOGE(TAG, "no PSRAM for what comes from Hobo");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_inbox = xMessageBufferCreateStatic(INBOX_BYTES, storage, &s_inbox_buffer);
    write_hello();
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
        .pingpong_timeout_sec = PONG_WAIT_S,
    };
    s_client = esp_websocket_client_init(&config);
    if (!s_client) {
        // Its address, as the client logs above: restarting would not mend it.
        ESP_LOGE(TAG, "Hobo cannot be reached at %s: set the board up again with "
                 "hobo-board-setup, giving --hobo-url as wss://<name or address>:<port>",
                 s->hobo_url);
        return false;
    }
    ESP_ERROR_CHECK(esp_websocket_register_events(s_client, WEBSOCKET_EVENT_ANY, on_event,
                                                  NULL));
    ESP_ERROR_CHECK(esp_websocket_client_start(s_client));
    return true;
}

bool link_receive(link_item_t *item) {
    size_t length = xMessageBufferReceive(s_inbox, s_taking, sizeof(s_taking), 0);
    uint8_t lost = s_lost;
    if (!length && lost) {
        // A loss there was no room to say, now that what came before it has been taken, and
        // before what the next connection brings: it is made reconnect_timeout_ms after.
        s_lost = 0;
        s_taking[0] = LINK_LOST;
        s_taking[1] = lost - 1;
        length = 2;
    }
    if (!length) {
        return false;
    }
    item->kind = s_taking[0];
    item->length = length - 1;
    memcpy(item->data, s_taking + 1, item->length);
    item->data[item->length] = '\0';
    return true;
}

// Send `length` bytes of `data`, as text or as binary, in the bindle's task.
static bool send_to_hobo(const char *data, size_t length, bool text) {
    if (!esp_websocket_client_is_connected(s_client)) {
        return false;
    }
    // As long as the WebSocket's task waits for room in the inbox meanwhile: WAIT for the
    // lock on sending, and WAIT for the network to take it. The send itself can take longer,
    // as each write waits up to network_timeout_ms: the audio that comes then and does not
    // fit is dropped, and the messages have the room kept for them (KEPT_FOR_MESSAGES).
    s_sending_until = (xTaskGetTickCount() + 2 * WAIT) | 1;
    int sent = text ? esp_websocket_client_send_text(s_client, data, length, WAIT)
                    : esp_websocket_client_send_bin(s_client, data, length, WAIT);
    s_sending_until = 0;
    return sent >= 0;
}

bool link_send(const char *message) {
    return send_to_hobo(message, strlen(message), true);
}

bool link_send_audio(const int16_t *pcm, size_t samples) {
    return send_to_hobo((const char *)pcm, samples * sizeof(int16_t), false);
}

void link_stop(void) {
    esp_websocket_client_stop(s_client);
}
