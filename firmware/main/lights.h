// The ring of seven lights around the board (WS2812, BINDLE_LIGHTS_GPIO): what the bindle is
// doing, at a glance, in the dashboard's colours: cyan for what is alive, amber and red for
// what is wrong. What to show is the bindle's to decide (bindle.c); this only shows it.
#pragma once

typedef enum {
    LIGHTS_IDLE,       // off: waiting for the wake word
    LIGHTS_LISTENING,  // cyan: hearing a command
    LIGHTS_ANSWER,     // violet: hearing the answer to what the reply asked
    LIGHTS_WAITING,    // one cyan light going round: Hobo is working on it
    LIGHTS_SPEAKING,   // white, breathing: a reply, or a timer
    LIGHTS_HELD,       // white, dim and still: the reply held while someone talks over it
    LIGHTS_TROUBLE,    // amber: something was not done, or the turn went wrong
    LIGHTS_OFFLINE,    // amber, slowly pulsing: no Wi-Fi or no Hobo, and trying again
    LIGHTS_BROKEN,     // red: what only a person can put right, with hobo-board-setup
} lights_t;

// Start the lights, `percent` bright (0: off), to show what lights_show is first told. At
// startup, before it. `order` is the order they take red, green and blue in, each once:
// "GRB", "RGB"... Lights that cannot be lit are only logged: the bindle works without.
void lights_start(int percent, const char *order);
// Show `what` from now on: at once, and logged as it changes. From one task only.
void lights_show(lights_t what);
