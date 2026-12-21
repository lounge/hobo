// The link to Hobo: one WebSocket over TLS, speaking the protocol in packages/protocol,
// whose module docstring is the spec. What Hobo sends is handed on in the order it came, for
// the bindle to take in its own task (link_receive); what it says (link_send) is sent in the
// order it said it by a task of the link's own, so that the bindle never waits on the network.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "settings.h"

#define LINK_MOST 4096  // the longest message from Hobo, and the most audio taken at a time

typedef enum {
    LINK_MESSAGE,  // a message, as JSON
    LINK_AUDIO,    // a piece of a reply's audio, as it came, in whole samples
    LINK_LOST,     // the link is lost: it is being made again. One byte, 1 if on Hobo's
                   // certificate, which only setting the board up again puts right
} link_kind_t;

typedef struct {
    link_kind_t kind;
    size_t length;
    char data[LINK_MOST + 1];  // a message is NUL-terminated
} link_item_t;

// Connect, say hello, and stay connected, connecting again whenever the link is lost. Each
// thing Hobo sends is told to `listener` with a task notification. At startup: it stops the
// board if there is no memory for what comes in and goes out. False, having said what to do,
// if Hobo's address in the settings is not one the client can use.
bool link_start(const settings_t *s, TaskHandle_t listener);
// The next thing that came from Hobo, if there is one. In the listener's task, as are the two
// below.
bool link_receive(link_item_t *item);
// Send a message, or a frame of the microphone's audio, of a frame's bytes at most: queued, to
// be sent in turn, and returns at once. False if it is dropped: the link is lost (LINK_LOST
// is on its way, or has come), or the network has held up what was sent before it for so long
// that there is no room for audio. What was said before a LINK_LOST that the listener has not
// yet taken is not sent: it was for the link that was lost, not the next.
bool link_send(const char *message);
bool link_send_audio(const int16_t *pcm, size_t samples);
// Disconnect, for good.
void link_stop(void);
