#include "settings.h"

#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

#define PARTITION "bindle"  // also the namespace in it

static const char *TAG = "settings";

static esp_err_t text(nvs_handle_t h, const char *key, char *out, size_t size) {
    esp_err_t err = nvs_get_str(h, key, out, &size);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "%s: %s", key, esp_err_to_name(err));
    }
    return err;
}

// A setting the board can go without, `most` at the most: a board set up before it was one
// has none, and is not set up again for it. Above `most`, written by something other than
// hobo-board-setup, it is taken as `most`.
static void optional(nvs_handle_t h, const char *key, uint8_t *out, uint8_t most) {
    if (nvs_get_u8(h, key, out) == ESP_OK && *out > most) {
        ESP_LOGW(TAG, "%s %u is more than %u: taken as %u", key, *out, most, most);
        *out = most;
    }
}

// R, G and B, each once, as lights.c counts on.
static bool an_order(const char *order) {
    return strlen(order) == 3 && strchr(order, 'R') && strchr(order, 'G') && strchr(order, 'B');
}

static void defaults(settings_t *out) {
    out->lights = SETTINGS_LIGHTS;
    out->mic_gain = SETTINGS_MIC_GAIN;
    out->loopback_gain = SETTINGS_LOOPBACK_GAIN;
    out->volume = SETTINGS_VOLUME;
    strcpy(out->lights_order, SETTINGS_LIGHTS_ORDER);
}

esp_err_t settings_load(settings_t *out) {
    memset(out, 0, sizeof(*out));
    defaults(out);
    esp_err_t err = nvs_flash_init_partition(PARTITION);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "no partition %s: %s", PARTITION, esp_err_to_name(err));
        return err;
    }
    nvs_handle_t h;
    err = nvs_open_from_partition(PARTITION, PARTITION, NVS_READONLY, &h);
    if (err == ESP_ERR_NVS_NOT_FOUND) {
        return ESP_ERR_NOT_FOUND;  // erased, or never set up
    }
    if (err != ESP_OK) {
        return err;
    }
    uint8_t layout = 0;
    err = nvs_get_u8(h, "layout", &layout);
    if (err == ESP_OK && layout != SETTINGS_LAYOUT) {
        ESP_LOGE(TAG, "layout %u, where this firmware knows %u: set it up again with a "
                 "hobo-board-setup of the same age", layout, SETTINGS_LAYOUT);
        err = ESP_ERR_INVALID_VERSION;
    }
    if (err == ESP_OK) {
        err = text(h, "wifi_ssid", out->wifi_ssid, sizeof(out->wifi_ssid));
    }
    if (err == ESP_OK) {
        err = text(h, "wifi_pass", out->wifi_pass, sizeof(out->wifi_pass));
    }
    if (err == ESP_OK) {
        err = text(h, "id", out->id, sizeof(out->id));
    }
    if (err == ESP_OK) {
        err = text(h, "room", out->room, sizeof(out->room));
    }
    // Read even when what came before could not be, so that a board whose settings cannot
    // be read says so in its lights' own colours.
    optional(h, "lights", &out->lights, 100);
    optional(h, "mic_gain", &out->mic_gain, SETTINGS_GAIN_MOST);
    optional(h, "loopback_gain", &out->loopback_gain, SETTINGS_GAIN_MOST);
    optional(h, "volume", &out->volume, 100);
    size_t order = sizeof(out->lights_order);
    esp_err_t got = nvs_get_str(h, "lights_order", out->lights_order, &order);
    if (got != ESP_ERR_NVS_NOT_FOUND && (got != ESP_OK || !an_order(out->lights_order))) {
        ESP_LOGW(TAG, "lights_order is not R, G and B, each once: taken as %s",
                 SETTINGS_LIGHTS_ORDER);
    }
    if (got != ESP_OK || !an_order(out->lights_order)) {
        strcpy(out->lights_order, SETTINGS_LIGHTS_ORDER);
    }
    if (err == ESP_OK) {
        err = text(h, "hobo_url", out->hobo_url, sizeof(out->hobo_url));
    }
    if (err == ESP_OK) {
        err = text(h, "token", out->token, sizeof(out->token));
    }
    size_t size = 0;
    if (err == ESP_OK) {
        err = nvs_get_str(h, "ca", NULL, &size);
    }
    if (err == ESP_OK) {
        out->ca = malloc(size);
        err = out->ca ? nvs_get_str(h, "ca", out->ca, &size) : ESP_ERR_NO_MEM;
    }
    nvs_close(h);
    if (err == ESP_OK && strncmp(out->hobo_url, "wss://", 6) != 0) {
        // Hobo refuses anything else beyond its own machine, and the token would be sent
        // for anyone on the network to read.
        ESP_LOGE(TAG, "hobo_url is not wss://");
        err = ESP_ERR_INVALID_ARG;
    }
    return err;
}
