// The network: Wi-Fi as the settings say, or under QEMU its emulated Ethernet.
#pragma once

#include "settings.h"

// Start it, and return once there is an address. Wi-Fi goes on trying for ever, and
// joins again by itself when it is lost.
void network_start(const settings_t *s);
