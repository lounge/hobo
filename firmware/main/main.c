// Hobo's bindle on an ESP32-S3 board: its settings, the network, its microphone and speaker,
// and its turns with Hobo. See ../README.md.

#include "bindle.h"
#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "lights.h"
#include "network.h"
#include "nvs_flash.h"
#include "sdkconfig.h"
#include "settings.h"
#include "update.h"

// This task's stack, which the bindle's turns run on (bindle_run), sized by hand. An update
// runs here too (update_run), over TLS, which takes 8 KB as the link's tasks have it: 4.1 KB
// was seen used under QEMU. Short of that, the most it was seen to use was 2.2 KB: the wake
// word, a turn's messages (cJSON nests no deeper than bindle.c allows) and their log, under
// QEMU; and starting the board's ring of lights and its Wi-Fi, as only a board does, built for
// QEMU without its Ethernet to see, up to esp_wifi_start, which QEMU cannot run (ESP-IDF's
// examples run it in a main task of 3.5 KB, its default). The board's microphone and speaker
// start here too (sound_start, in sound.c), which no board has run yet: see again then.
// tests/test_firmware.py fails on a stack that came within half a kilobyte of overflowing,
// which restarts the board.
#define MAIN_STACK 8192
#if CONFIG_ESP_MAIN_TASK_STACK_SIZE < MAIN_STACK
#error "The main task's stack is smaller than the bindle needs: firmware/sdkconfig sets it \
below what sdkconfig.defaults says, and ESP-IDF keeps what it says. Delete it and build again."
#endif

static const char *TAG = "main";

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
    update_start();
    static settings_t settings;
    err = settings_load(&settings);
    lights_start(settings.lights, settings.lights_order);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "%s: set it up with hobo-board-setup (see the README)",
                 err == ESP_ERR_NOT_FOUND ? "not set up" : "its settings cannot be read");
        update_failed();  // a firmware on trial goes back to the one before, which read them
        lights_show(LIGHTS_BROKEN);  // kept lit by their own task
        return;
    }
    lights_show(LIGHTS_OFFLINE);  // until Hobo is there: the bindle's from then on
    ESP_LOGI(TAG, "%s%s%s, for Hobo at %s", settings.id, settings.room[0] ? " in " : "",
             settings.room, settings.hobo_url);
    // What a board is tuned by (hobo-board-setup), as it took it.
    ESP_LOGI(TAG, "the microphones at %u dB, the loopback at %u dB, the speaker at %u of 100; "
             "the lights %u%% bright, in %s", settings.mic_gain, settings.loopback_gain,
             settings.volume, settings.lights, settings.lights_order);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    network_start(&settings);
    bindle_run(&settings);  // in this task, whose stack is sized for it above
}
