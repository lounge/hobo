// Hobo's bindle on an ESP32-S3 board: so far its settings, the network, and the link to
// Hobo, sending a recorded command. See ../README.md.

#include <stdint.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_partition.h"
#include "link.h"
#include "network.h"
#include "nvs_flash.h"
#include "settings.h"

static const char *TAG = "bindle";

// How long the chime hobo-board-setup wrote is, in seconds: 0 for none. Its layout is
// in packages/hobo/src/hobo/board.py. Played once there is a speaker.
static float chime_seconds(void) {
    const esp_partition_t *part = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_UNDEFINED, "chime");
    struct { char magic[4]; uint32_t rate, length; } head;
    if (!part || esp_partition_read(part, 0, &head, sizeof(head)) != ESP_OK
        || memcmp(head.magic, "CHIM", 4) || !head.rate) {
        return 0;
    }
    return head.length / 2.0f / head.rate;
}

void app_main(void) {
    ESP_LOGI(TAG, "Hobo's bindle, firmware %s", esp_app_get_description()->version);
    // ESP-IDF's own store, where Wi-Fi keeps its state: started afresh if what is on it
    // is of another layout, as after another firmware.
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    static settings_t settings;
    err = settings_load(&settings);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "%s: set it up with hobo-board-setup (see the README)",
                 err == ESP_ERR_NOT_FOUND ? "not set up" : "its settings cannot be read");
        return;
    }
    ESP_LOGI(TAG, "%s%s%s, for Hobo at %s; a chime of %.2f s", settings.id,
             settings.room[0] ? " in " : "", settings.room, settings.hobo_url,
             chime_seconds());
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    network_start(&settings);
    link_run(&settings);
}
