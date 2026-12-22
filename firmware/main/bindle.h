// The bindle's turns: wait for the wake word, send the command, play the reply, as the
// Python bindle does (packages/bindle/src/bindle/client.py).
#pragma once

#include "settings.h"

// Serve Hobo, in the calling task, app_main's, whose stack is sized for it (main.c): what it
// says goes over TLS from the link's own task. Never returns. If Hobo turns the bindle away
// (its token is not Hobo's) it stops serving and waits there, as the Python bindle stops
// then: it would be turned away every time. So too if Hobo's address in the settings cannot
// be used.
void bindle_run(const settings_t *s);
