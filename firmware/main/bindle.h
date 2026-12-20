// The bindle's turns: wait for the wake word, send the command, play the reply, as the
// Python bindle does (packages/bindle/src/bindle/client.py).
#pragma once

#include "settings.h"

// Serve Hobo, in the calling task, which needs 8 KB of stack: it sends over TLS. Returns
// only if Hobo turns the bindle away (its token is not Hobo's), as the Python bindle stops
// then: it would be turned away every time.
void bindle_run(const settings_t *s);
