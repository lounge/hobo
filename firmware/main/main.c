// Hobo's bindle on an ESP32-S3 board: its settings, the network, and its turns with Hobo,
// with stand-ins for the microphone and speaker so far. See ../README.md.

#include "bindle.h"
#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "lights.h"
#include "network.h"
#include "nvs_flash.h"
#include "settings.h"

static const char *TAG = "bindle";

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
    lights_start(err == ESP_OK ? settings.lights : SETTINGS_LIGHTS);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "%s: set it up with hobo-board-setup (see the README)",
                 err == ESP_ERR_NOT_FOUND ? "not set up" : "its settings cannot be read");
        lights_show(LIGHTS_BROKEN);  // kept lit by their own task
        return;
    }
    lights_show(LIGHTS_OFFLINE);  // until Hobo is there: the bindle's from then on
    ESP_LOGI(TAG, "%s%s%s, for Hobo at %s", settings.id, settings.room[0] ? " in " : "",
             settings.room, settings.hobo_url);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    network_start(&settings);
    bindle_run(&settings);  // in this task: its stack is CONFIG_ESP_MAIN_TASK_STACK_SIZE
}
