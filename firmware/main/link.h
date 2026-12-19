// The link to Hobo: one WebSocket over TLS, speaking the protocol in packages/protocol,
// whose module docstring is the spec.
#pragma once

#include "settings.h"

// Connect, say hello, and stay connected, connecting again whenever the link is lost.
// Returns only if Hobo turns the bindle away (its token is not Hobo's), as the Python
// bindle stops then: it would be turned away every time.
void link_run(const settings_t *s);
