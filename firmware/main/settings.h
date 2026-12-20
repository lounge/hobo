// The bindle's settings, as hobo-board-setup writes them: partition `bindle`, namespace
// `bindle`. Their layout is in packages/hobo/src/hobo/board.py; keep the two in step.
#pragma once

#include <stdint.h>

#include "esp_err.h"

#define SETTINGS_LAYOUT 1  // `layout`: these keys. Another is refused, not misread
#define SETTINGS_LIGHTS 30  // `lights` on a board set up before it was a setting: board.LIGHTS

typedef struct {
    char wifi_ssid[33];  // 32 bytes at most, as Wi-Fi has it
    char wifi_pass[65];  // a passphrase of up to 63, or a key as 64 hex digits; "" if open
    char id[64];
    char room[64];       // "" if it has none
    uint8_t lights;      // how bright the ring of lights is, in percent: 0 for off
    char hobo_url[256];  // wss:// only
    char token[256];
    char *ca;            // hobo-ca.pem, NUL-terminated: Hobo's certificate is checked by it
} settings_t;

// Read them. ESP_ERR_NOT_FOUND: the board has not been set up (or not since it was erased).
esp_err_t settings_load(settings_t *out);
