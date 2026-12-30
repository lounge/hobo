#include "link.h"

#include <string.h>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_websocket_client.h"
#include "freertos/message_buffer.h"
#include "freertos/ringbuf.h"
#include "sdkconfig.h"
#include "sound.h"
#include "update.h"
#include "wake_word.h"

#if !CONFIG_ESP_WS_CLIENT_SEPARATE_TX_LOCK
#error "The WebSocket's own lock for sending is off: firmware/sdkconfig was made before \
sdkconfig.defaults turned it on, and ESP-IDF keeps what it says. Delete it and build again."
#endif
// Hobo is at its .local name, as hobo-board-setup gives it, which lwIP asks the network for
// by mDNS only with this on.
#if !CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES
#error "lwIP does not ask for .local names: firmware/sdkconfig was made before \
sdkconfig.defaults turned CONFIG_LWIP_DNS_SUPPORT_MDNS_QUERIES on, and ESP-IDF keeps what it \
says. Delete it and build again."
#endif

// What has come from Hobo and the bindle has not yet taken, in PSRAM. The bindle takes it at
// once, as it never waits on the network (the sender sends for it): this holds what comes while
// it works out the microphone's frames, as a reply comes in bursts, faster than it is said.
// Audio and messages wait alike for room in it. While the bindle sent in its own task, and took
// nothing while the network held a send up, audio left room for the messages behind it, or a
// `speak_end` was dropped with it; now that it never stops taking, none is dropped but once it
// has stopped for good.
#define INBOX_BYTES (64 * 1024)
// How long the sender waits for the lock the client sends under, and for the network to take
// each of the two pieces of a send, its frame's header and then what it says: a send held up
// for longer fails, and the link is lost. Each piece fits once the network takes any, as a
// frame is under half of lwIP's buffer for what is sent (CONFIG_LWIP_TCP_SND_BUF_DEFAULT), so
// the sender holds the lock for twice this at most. The WebSocket's task waits as long for
// room in the inbox, which is never long in coming, as the bindle takes what comes at once:
// none in this long means it has stopped for good (link_stop).
#define WAIT_MS 2000
#define WAIT pdMS_TO_TICKS(WAIT_MS)
// The client's own task waits for that lock to ping, and to answer Hobo's pings. When it cannot
// have it in time to answer, it ends the link, and closes the connection under the sender's
// send, which the network was holding up and which goes on using it: so it waits for longer
// than the sender can hold the lock (sdkconfig.defaults).
#if CONFIG_ESP_WS_CLIENT_TX_LOCK_TIMEOUT_MS <= 2 * WAIT_MS
#error "The WebSocket client gives up on its lock sooner than the sender can hold it: \
firmware/sdkconfig was made before sdkconfig.defaults set CONFIG_ESP_WS_CLIENT_TX_LOCK_TIMEOUT_MS, \
and ESP-IDF keeps what it says. Delete it and build again."
#endif
// How long the client's own task waits for the network at each step: to connect, TLS and all
// (0.7 s under QEMU), for each piece of its ping or of its answer to Hobo's to go out, holding
// the sender's lock, and for the rest of a frame from Hobo. It reads nothing meanwhile: at the
// client's default, 10 s, a ping into a connection that had stalled kept what Hobo sent from
// the bindle for that long, and twice that for an answer. Now as long as the sender may hold
// the lock in a send.
#define NETWORK_WAIT_MS (2 * WAIT_MS)
// The hello, with its id, token and room escaped: at most six bytes for each of theirs. The
// rest, with its firmware's SHA-256 in hex and the machine, takes under 256.
#define HELLO_MOST (6 * (sizeof(((settings_t *)0)->id) + sizeof(((settings_t *)0)->token) \
                         + sizeof(((settings_t *)0)->room) + 64) + 256)
// How often the board pings Hobo, and how long Hobo may leave a ping unanswered before the
// link is taken for lost: as the Python bindle does (websockets' 20 s and 20 s), and as often
// as Hobo pings the board. Each ping, and each answer to Hobo's, is a moment the client's task
// waits for the sender's lock and the network, reading nothing: at the client's default, a
// ping every 10 s, there were twice as many. Its default wait for an answer, 120 s, left a
// board deaf for two minutes after Hobo went away without closing.
#define PING_EVERY_S 20
#define PONG_WAIT_S 20
#define FRAME_MS (MIC_FRAME_SAMPLES * 1000 / MIC_RATE)
// As WAIT counts on: a frame, with what TLS adds to it, fits once lwIP takes any of it.
_Static_assert(MIC_FRAME_BYTES + 64 <= CONFIG_LWIP_TCP_SND_BUF_DEFAULT / 2,
               "a frame no longer fits in lwIP's buffer once it takes any: see WAIT in link.c");
// What the bindle has said and the sender has not yet sent, in the order it said it, in a
// ring buffer in PSRAM. It is empty but while the network holds a send up, as Wi-Fi does now
// and then. In order, a message waits behind the audio said before it: half a second of the
// microphone's, about what its own queue held while the bindle sent in its own task
// (audio.c), rides out a moment's hold-up, and a `wake` or a `played` does not wait long
// behind it on a slow link. Audio past that is dropped, as the microphone cannot wait.
#define OUTBOX_AUDIO (500 / FRAME_MS)  // frames
// What audio leaves to the messages, which are not dropped for it: a `played` every half
// second while a reply plays, and the odd `wake` or `image`, each under 100 bytes. This holds
// 80 of them, 40 s of `played`: a link held up for that long has been lost, as a send fails
// after WAIT for the lock and WAIT for the network to take each piece, the client's own ping
// or answer gives up after NETWORK_WAIT_MS for each of its pieces, and Hobo gives up on a
// board that leaves its ping unanswered for 20 s.
#define KEPT_FOR_MESSAGES (8 * 1024)
// An item as the ring buffer keeps it: rounded up to 4 bytes, after a header of 8. As
// freertos/ringbuf.h says of RINGBUF_TYPE_NOSPLIT, and ESP-IDF's guide to it: what it
// promises, not its private header read, which no public name gives the size of.
#define ITEM_BYTES(length) ((((sizeof(outgoing_t) + (length)) + 3) & ~(size_t)3) + 8)
// A frame more than audio takes at most: a ring buffer that keeps each item whole leaves its
// end unused when the next does not fit there.
#define OUTBOX_BYTES ((OUTBOX_AUDIO + 1) * ITEM_BYTES(MIC_FRAME_BYTES) + KEPT_FOR_MESSAGES)
// The sender's task: TLS runs in it, as it encrypts what it sends.
#define SENDER_STACK 8192
// As the WebSocket's task: the link's two, below the sound's (audio.c), above the bindle's.
#define SENDER_PRIORITY 5
// Between two tries of a message, should a send fail at once: not to spin above the bindle.
#define RETRY pdMS_TO_TICKS(100)

// How each item in the outbox begins, before what it says.
typedef struct {
    // The links lost that the bindle had been told of when it said this. One lost since that
    // it had not been told of is the link this was said on: it is not sent on the next.
    uint32_t losses;
    bool audio;  // a frame of the microphone's, sent as binary; else a message, as text
} outgoing_t;

static const char *TAG = "link";
static const settings_t *s_settings;
static TaskHandle_t s_listener;
static esp_websocket_client_handle_t s_client;
static MessageBufferHandle_t s_inbox;
static StaticMessageBuffer_t s_inbox_buffer;
static RingbufHandle_t s_outbox;
static StaticRingbuffer_t s_outbox_buffer;
// The WebSocket's task's (and the sender's, to say the link is lost), and the bindle's: a
// message's kind, then what it holds.
static char *s_hello;  // written once, in PSRAM: the same for every connection
static uint8_t s_putting[1 + LINK_MOST];
static uint8_t s_taking[1 + LINK_MOST];
// What Hobo sends comes in frames, each handed on by the client in pieces as the network
// brought it, with the frame's length and where in it the piece begins. A message is one
// frame, as Hobo sends them, or several (RFC 6455's fragments, which a WebSocket may make of
// any): the first says whether it is text or audio, the rest are continuations, and the last
// is marked `fin`. The client ends the link on frames out of that order. Pings may come
// between them, which the client answers itself.
static bool s_audio;        // the message coming is audio, not text
static size_t s_frame_at;   // where in it the frame coming begins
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
// Links lost, as told in the inbox, and of those, how many the bindle has taken
// (link_receive): each counted by the task that writes it alone.
static volatile uint32_t s_losses;
static uint32_t s_losses_told;
// Frames of audio put in the outbox, by the bindle, and taken out, by the sender: what is
// between the two is what waits.
static volatile uint32_t s_audio_in, s_audio_out;
// The bindle's: audio has been dropped, as has been said, since the sender last caught up.
static bool s_dropping;

// Hand on what s_putting holds: its kind, then `length` bytes. In the WebSocket's task, or in
// the sender's when a send fails and the link is lost, each under the client's lock, which
// the client dispatches its events under: one writes to the inbox at a time, as a message
// buffer needs.
static void put_in(size_t length) {
    static const char *const KINDS[] = {"a message", "some of the reply",
                                        "word that the link is lost"};
    link_kind_t kind = s_putting[0];
    if (!xMessageBufferSend(s_inbox, s_putting, 1 + length, WAIT)) {
        ESP_LOGE(TAG, "the bindle is not taking what Hobo sends: %s is lost", KINDS[kind]);
    } else if (kind == LINK_LOST) {
        // Once it is in: counted before, a loss the bindle was never told of would keep all
        // it says from being sent.
        s_losses++;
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

// The next piece of a binary message: handed on as whole samples.
static void hand_on_audio(const uint8_t *data, size_t length) {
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

// Whether what `out` says is for the link that is up: none has been lost since it was said
// that the bindle had not been told of.
static bool for_this_link(const outgoing_t *out) {
    return (int32_t)(out->losses - s_losses) >= 0 && esp_websocket_client_is_connected(s_client);
}

// The sender's task: what the bindle said, in order, sent as the network takes it. A send that
// fails takes the client's lock, which its own task receives under, to say the link is lost:
// it waits at most for what that task is handing on, which the bindle takes at once.
static void send_all(void *arg) {
    (void)arg;
    for (;;) {
        size_t length = 0;
        outgoing_t *out = xRingbufferReceive(s_outbox, &length, portMAX_DELAY);
        if (!out) {
            continue;
        }
        const char *data = (const char *)(out + 1);
        length -= sizeof(*out);
        bool audio = out->audio;
        // A send that fails with the link still up waited WAIT for the lock the client's own
        // task holds while it pings, or answers Hobo's ping. A message is sent again, as Hobo
        // never hears a `wake` dropped, and the bindle waits half a minute for its answer; a
        // frame of audio is not, as the frames after it are worth more.
        while (for_this_link(out)) {
            int sent = audio ? esp_websocket_client_send_bin(s_client, data, length, WAIT)
                             : esp_websocket_client_send_text(s_client, data, length, WAIT);
            if (sent >= 0 || audio) {
                break;
            }
            vTaskDelay(RETRY);
        }
        vRingbufferReturnItem(s_outbox, out);
        if (audio) {
            s_audio_out++;
        }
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
    // What it runs, for Hobo to offer it the firmware it has for that machine (update.c).
    cJSON_AddStringToObject(m, "firmware", update_firmware());
    cJSON_AddStringToObject(m, "machine", update_machine());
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

// A piece of a frame from Hobo: audio handed on as it comes, and a message once it is whole.
static void on_data(const esp_websocket_event_data_t *data) {
    bool begins = data->op_code == WS_TRANSPORT_OPCODES_TEXT
                  || data->op_code == WS_TRANSPORT_OPCODES_BINARY;
    if (!begins && data->op_code != WS_TRANSPORT_OPCODES_CONT) {
        return;  // a ping, a pong or Hobo closing, which the client sees to
    }
    if (begins && data->payload_offset == 0) {
        s_audio = data->op_code == WS_TRANSPORT_OPCODES_BINARY;
        s_frame_at = 0;
        s_has_half = false;
    }
    bool frame_ends = data->payload_offset + data->data_len == data->payload_len;
    if (s_audio) {
        if (data->data_len > 0) {
            hand_on_audio((const uint8_t *)data->data_ptr, data->data_len);
        }
        return;
    }
    size_t at = s_frame_at + data->payload_offset;
    size_t end = at + data->data_len;
    if (end <= LINK_MOST) {
        memcpy(s_text + at, data->data_ptr, data->data_len);
    }
    if (!frame_ends) {
        return;
    }
    s_frame_at = end;
    if (!data->fin) {
        return;  // more of it comes in the next frame
    }
    if (end > LINK_MOST) {
        ESP_LOGW(TAG, "a message too long to read, %u bytes", (unsigned)end);
    } else {
        hand_on(LINK_MESSAGE, s_text, end);
    }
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
        on_data(data);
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
    uint8_t *outbox = heap_caps_malloc(OUTBOX_BYTES, MALLOC_CAP_SPIRAM);
    if (!outbox) {
        ESP_LOGE(TAG, "no PSRAM for what goes to Hobo");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_outbox = xRingbufferCreateStatic(OUTBOX_BYTES, RINGBUF_TYPE_NOSPLIT, outbox,
                                       &s_outbox_buffer);
    if (xTaskCreate(send_all, "sender", SENDER_STACK, NULL, SENDER_PRIORITY, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the task that sends to Hobo");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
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
        .network_timeout_ms = NETWORK_WAIT_MS,
        .ping_interval_sec = PING_EVERY_S,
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
    if (!length) {
        return false;
    }
    item->kind = s_taking[0];
    item->length = length - 1;
    memcpy(item->data, s_taking + 1, item->length);
    item->data[item->length] = '\0';
    if (item->kind == LINK_LOST) {
        s_losses_told++;  // what the bindle says from now on is not for the link that was lost
    }
    return true;
}

// Put what the bindle says in the outbox, for the sender, at once: never waiting for room.
static bool say(const void *data, size_t length, bool audio) {
    if (!esp_websocket_client_is_connected(s_client)) {
        return false;  // nothing to send it on: LINK_LOST is on its way, or has come
    }
    if (length > MIC_FRAME_BYTES) {
        ESP_LOGE(TAG, "too long to send to Hobo: %u bytes", (unsigned)length);
        return false;
    }
    void *item = NULL;
    if (!audio || s_audio_in - s_audio_out < OUTBOX_AUDIO) {
        xRingbufferSendAcquire(s_outbox, &item, sizeof(outgoing_t) + length, 0);
    }
    if (!item) {
        if (!audio) {
            // Audio leaves room for the messages: they fill it only on a link held up for
            // longer than it is kept (KEPT_FOR_MESSAGES).
            ESP_LOGE(TAG, "the network is holding up what the bindle sends: a message is lost");
        } else if (!s_dropping) {
            ESP_LOGW(TAG, "the network is holding up what the bindle sends: dropping the "
                     "microphone's audio");
        }
        s_dropping = s_dropping || audio;
        return false;
    }
    outgoing_t *out = item;
    out->losses = s_losses_told;
    out->audio = audio;
    memcpy(out + 1, data, length);
    xRingbufferSendComplete(s_outbox, item);
    if (audio) {
        // Once the sender has caught up, more dropped is said again; until then not, as on
        // a slow link a frame now and then fits, between those dropped.
        s_dropping = s_dropping && s_audio_in != s_audio_out;
        s_audio_in++;
    }
    return true;
}

bool link_send(const char *message) {
    return say(message, strlen(message), false);
}

bool link_send_audio(const int16_t *pcm, size_t samples) {
    return say(pcm, samples * sizeof(int16_t), true);
}

void link_stop(void) {
    esp_websocket_client_stop(s_client);
}
