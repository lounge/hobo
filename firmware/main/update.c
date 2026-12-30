#include "update.h"

#include <stdio.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_heap_caps.h"
#include "esp_https_ota.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

static const char *TAG = "update";

// A rollback is the bootloader's, which a board's first flash over USB brings: a firmware that
// took an update without it would keep whatever it was given, working or not.
#if !CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE
#error "The bootloader cannot take back an update that fails: firmware/sdkconfig was made \
before sdkconfig.defaults set CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE, and ESP-IDF keeps what it \
says. Delete it and build again."
#endif

// What a firmware on trial has to reach Hobo in: Wi-Fi and TLS take seconds, and a Hobo that
// has just sent the update is there. Past this it is given up, as one that cannot.
#define TRIAL_US (5 * 60 * 1000000LL)
// Read and written a piece at a time: the most taken from TLS at once.
#define PIECE 4096

// What the firmware is built for, at a place Hobo reads it from in a build: after ESP-IDF's
// own description (esp_app_desc_t), as its docs place one of an app's own. hobo/firmware.py
// reads the two; keep them in step.
typedef struct {
    char magic[8];     // "bindle", NUL-padded
    char machine[32];  // CONFIG_BINDLE_MACHINE, NUL-terminated
} bindle_desc_t;

_Static_assert(sizeof(CONFIG_BINDLE_MACHINE) <= sizeof(((bindle_desc_t *)0)->machine),
               "CONFIG_BINDLE_MACHINE is longer than Hobo reads: 31 characters at most");

const __attribute__((section(".rodata_custom_desc"))) bindle_desc_t bindle_desc = {
    .magic = "bindle",
    .machine = CONFIG_BINDLE_MACHINE,
};

static char s_firmware[2 * sizeof(((esp_app_desc_t *)0)->app_elf_sha256) + 1];
static bool s_on_trial;
static esp_timer_handle_t s_trial;

static void hex(const uint8_t *bytes, size_t length, char *out) {
    for (size_t i = 0; i < length; i++) {
        sprintf(out + 2 * i, "%02x", bytes[i]);
    }
}

// Start again, a moment after the bootloader's record (otadata) was last written. Under QEMU,
// a board that restarts as soon as it has written it, as esp_ota_mark_app_invalid_rollback_
// and_reboot does, stops six times in eight with core 1 panicking in the ROM; a tenth of a
// second after, it never did. A board loses nothing by the wait.
static void restart(void) {
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_restart();
}

// Give this firmware up for the one before it, and start that.
static void go_back(void) {
    esp_err_t err = esp_ota_mark_app_invalid_rollback();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "cannot go back (%s): this firmware goes on", esp_err_to_name(err));
        return;
    }
    restart();
}

static void trial_over(void *arg) {
    (void)arg;
    ESP_LOGE(TAG, "this firmware has not reached Hobo in %lld minutes: going back to the one "
             "before", TRIAL_US / 60000000);
    go_back();
}

void update_start(void) {
    const esp_app_desc_t *app = esp_app_get_description();
    hex(app->app_elf_sha256, sizeof(app->app_elf_sha256), s_firmware);
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    s_on_trial = esp_ota_get_state_partition(running, &state) == ESP_OK
                 && state == ESP_OTA_IMG_PENDING_VERIFY;
    ESP_LOGI(TAG, "firmware %.16s for %s, from %s%s", s_firmware, bindle_desc.machine,
             running->label, s_on_trial ? ": on trial, until Hobo lets it in" : "");
    if (s_on_trial) {
        const esp_timer_create_args_t trial = {.callback = trial_over, .name = "trial"};
        ESP_ERROR_CHECK(esp_timer_create(&trial, &s_trial));
        ESP_ERROR_CHECK(esp_timer_start_once(s_trial, TRIAL_US));
    }
}

const char *update_firmware(void) {
    return s_firmware;
}

const char *update_machine(void) {
    return bindle_desc.machine;
}

void update_kept(void) {
    if (!s_on_trial) {
        return;
    }
    esp_timer_stop(s_trial);
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    s_on_trial = err != ESP_OK;
    if (err == ESP_OK) {
        ESP_LOGI(TAG, "kept: Hobo let it in");
    } else {
        ESP_LOGE(TAG, "not kept (%s): the board starts the firmware before it when it next "
                 "starts", esp_err_to_name(err));
    }
}

void update_failed(void) {
    if (s_on_trial) {
        ESP_LOGE(TAG, "this firmware cannot go on: going back to the one before");
        go_back();
    }
}

// Whether `offered` is the firmware this board went back from: given again, it would only be
// given up again, at each start of Hobo's.
static bool tried_before(const esp_app_desc_t *offered) {
    const esp_partition_t *given_up = esp_ota_get_last_invalid_partition();
    esp_app_desc_t was;
    return given_up && esp_ota_get_partition_description(given_up, &was) == ESP_OK
           && !memcmp(was.app_elf_sha256, offered->app_elf_sha256, sizeof(was.app_elf_sha256));
}

// Fetch it into the partition not running, and set the board to start it.
static esp_err_t fetch(const settings_t *s, const char *url) {
    esp_http_client_config_t http = {
        .url = url,
        .cert_pem = s->ca,  // Hobo's certificate checked by it, and its name or address
        .timeout_ms = 10000,
        .buffer_size = PIECE,
        .keep_alive_enable = true,
    };
    esp_https_ota_config_t config = {
        .http_config = &http,
        // Written to flash from it, while the cache, and with it PSRAM, is off.
        .buffer_caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT,
    };
    esp_https_ota_handle_t ota = NULL;
    esp_err_t err = esp_https_ota_begin(&config, &ota);
    esp_app_desc_t offered;
    if (err == ESP_OK) {
        err = esp_https_ota_get_img_desc(ota, &offered);
    }
    if (err == ESP_OK && tried_before(&offered)) {
        ESP_LOGW(TAG, "firmware %s was tried here, and given up: not again", offered.version);
        err = ESP_ERR_INVALID_VERSION;
    }
    while (err == ESP_OK) {
        err = esp_https_ota_perform(ota);
        if (err == ESP_ERR_HTTPS_OTA_IN_PROGRESS) {
            err = ESP_OK;
        } else {
            break;
        }
    }
    if (err == ESP_OK && !esp_https_ota_is_complete_data_received(ota)) {
        err = ESP_ERR_INVALID_SIZE;  // the connection ended before the firmware did
    }
    if (err == ESP_OK) {
        int bytes = esp_https_ota_get_image_len_read(ota);
        err = esp_https_ota_finish(ota);  // checks it whole, and sets the board to start it
        if (err == ESP_OK) {
            ESP_LOGI(TAG, "fetched firmware %s, %d KB", offered.version, bytes / 1024);
        }
    } else if (ota) {
        esp_https_ota_abort(ota);
    }
    return err;
}

void update_run(const settings_t *s, const char *path) {
    // Hobo's address as the link has it, wss:// and its name and port, with Hobo's path for
    // the firmware in place of the rest.
    static char url[sizeof(s->hobo_url) + 128];
    const char *host = s->hobo_url + strlen("wss://");
    snprintf(url, sizeof(url), "https://%.*s%s", (int)strcspn(host, "/?#"), host, path);
    ESP_LOGI(TAG, "fetching the firmware Hobo has for this board");
    int64_t began = esp_timer_get_time();
    esp_err_t err = fetch(s, url);
    // As the bindle logs it when it falls idle (bindle.c): TLS ran on this task's stack.
    ESP_LOGI(TAG, "in %.1f s; stacks never used: main %u",
             (double)(esp_timer_get_time() - began) / 1e6,
             (unsigned)uxTaskGetStackHighWaterMark(NULL));
    if (err != ESP_OK) {
        // Started again, it connects as before: Hobo offers each firmware once while it runs.
        ESP_LOGE(TAG, "not updated (%s): starting again with this firmware",
                 esp_err_to_name(err));
    }
    restart();
}
