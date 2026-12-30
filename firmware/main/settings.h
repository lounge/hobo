// The bindle's settings, as hobo-board-setup writes them: partition `bindle`, namespace
// `bindle`. Their layout is in packages/hobo/src/hobo/board.py; keep the two in step.
#pragma once

#include <stdint.h>

#include "esp_err.h"

#define SETTINGS_LAYOUT 1  // `layout`: these keys. Another is refused, not misread
// What a board set up before each was a setting takes, as does one whose settings cannot be
// read: board.py's values of the same names (board.LIGHTS...).
#define SETTINGS_LIGHTS 30  // `lights`
#define SETTINGS_MIC_GAIN 30  // `mic_gain`
#define SETTINGS_LOOPBACK_GAIN 30  // `loopback_gain`
#define SETTINGS_VOLUME 60  // `volume`
#define SETTINGS_LIGHTS_ORDER "GRB"  // `lights_order`
#define SETTINGS_GAIN_MOST 37  // dB: a gain above it is taken as it

typedef struct {
    char wifi_ssid[33];  // 32 bytes at most, as Wi-Fi has it
    char wifi_pass[65];  // a passphrase of up to 63, or a key as 64 hex digits; "" if open
    char id[64];
    char room[64];       // "" if it has none
    uint8_t lights;      // how bright the ring of lights is, in percent: 0 for off
    char hobo_url[256];  // wss:// only
    char token[256];
    char *ca;            // hobo-ca.pem, NUL-terminated: Hobo's certificate is checked by it
    // The board's sound, as it is tuned (sound.c): gains in dB, the volume of 100.
    uint8_t mic_gain;
    uint8_t loopback_gain;
    uint8_t volume;
    char lights_order[4];  // R, G and B, each once, in the order the lights take them
} settings_t;

// Read them. ESP_ERR_NOT_FOUND: the board has not been set up (or not since it was erased).
// Those it can go without (lights, and mic_gain to lights_order) are as SETTINGS_... say
// where they cannot be read, whatever it returns.
esp_err_t settings_load(settings_t *out);
