#include "network.h"

#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "sdkconfig.h"

#if CONFIG_ETH_USE_OPENETH
#include "esp_eth.h"
#else
#include "esp_wifi.h"
#endif

#define GOT_ADDRESS BIT0

static const char *TAG = "network";
static EventGroupHandle_t s_events;

static void on_address(void *arg, esp_event_base_t base, int32_t id, void *data) {
    (void)arg;
    (void)base;
    (void)id;  // the one event it is registered for
    const ip_event_got_ip_t *got = data;
    ESP_LOGI(TAG, "address " IPSTR, IP2STR(&got->ip_info.ip));
    xEventGroupSetBits(s_events, GOT_ADDRESS);
}

#if CONFIG_ETH_USE_OPENETH

// QEMU's Ethernet, as ESP-IDF's own examples start it: its user network hands out an
// address, and reaches the machine QEMU runs on and its network.
static void start(const settings_t *s) {
    esp_netif_config_t netif_config = ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *netif = esp_netif_new(&netif_config);
    eth_mac_config_t mac_config = ETH_MAC_DEFAULT_CONFIG();
    eth_phy_config_t phy_config = ETH_PHY_DEFAULT_CONFIG();
    phy_config.autonego_timeout_ms = 100;
    esp_eth_mac_t *mac = esp_eth_mac_new_openeth(&mac_config);
    esp_eth_phy_t *phy = esp_eth_phy_new_dp83848(&phy_config);
    esp_eth_config_t config = ETH_DEFAULT_CONFIG(mac, phy);
    esp_eth_handle_t eth = NULL;
    ESP_ERROR_CHECK(esp_eth_driver_install(&config, &eth));
    ESP_ERROR_CHECK(esp_netif_attach(netif, esp_eth_new_netif_glue(eth)));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, on_address, NULL));
    ESP_ERROR_CHECK(esp_eth_start(eth));
    ESP_LOGI(TAG, "QEMU's Ethernet, in place of Wi-Fi %s", s->wifi_ssid);
}

#else

#define RETRY_US (1000 * 1000LL)  // not as fast as it can, into a router refusing it

static esp_timer_handle_t s_retry;
static const char *s_ssid;

static void retry(void *arg) {
    (void)arg;
    esp_wifi_connect();
}

// What a person can do about it, for the reasons a setting is the likely cause; "" for the
// others, which pass by themselves (the router restarting, the board out of range).
static const char *what_to_do(uint8_t reason) {
    switch (reason) {
    case WIFI_REASON_NO_AP_FOUND:
    case WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY:
    case WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD:
        return ": no network of that name answers. If it is spelt wrong, set the board up "
               "again with hobo-board-setup";
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_MIC_FAILURE:
        return ": the password may be wrong. If so, set the board up again with "
               "hobo-board-setup";
    default:
        return "";
    }
}

static void on_wifi(void *arg, esp_event_base_t base, int32_t id, void *data) {
    (void)arg;
    (void)base;  // WIFI_EVENT, the one base it is registered for
    if (id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *lost = data;
        ESP_LOGW(TAG, "not on %s (reason %d)%s: trying again", s_ssid, lost->reason,
                 what_to_do(lost->reason));
        xEventGroupClearBits(s_events, GOT_ADDRESS);
        // Later, from a timer: this handler runs in the system's event loop, which would
        // wait meanwhile with every other event of the network.
        esp_timer_start_once(s_retry, RETRY_US);
    }
}

static void start(const settings_t *s) {
    s_ssid = s->wifi_ssid;
    const esp_timer_create_args_t retrying = {.callback = retry, .name = "wifi retry"};
    ESP_ERROR_CHECK(esp_timer_create(&retrying, &s_retry));
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(netif, s->id);  // as the router lists it
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    // The settings are where the network is kept: Wi-Fi keeps no copy of its own to go
    // stale when the board is set up again.
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_address, NULL));
    // Copied whole, and without their end where they fill their fields: a name of 32 bytes,
    // and a key of 64 hex digits, which Wi-Fi tells from a passphrase by its length. All of
    // it nought first: `= {0}` is of the union's first member, `.ap`, and leaves what `.sta`
    // has beyond it as it was on the stack.
    wifi_config_t config;
    memset(&config, 0, sizeof(config));
    memcpy(config.sta.ssid, s->wifi_ssid, strnlen(s->wifi_ssid, sizeof(config.sta.ssid)));
    memcpy(config.sta.password, s->wifi_pass,
           strnlen(s->wifi_pass, sizeof(config.sta.password)));
    config.sta.threshold.authmode = s->wifi_pass[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &config));
    ESP_ERROR_CHECK(esp_wifi_start());
    // Audio goes both ways all the time it listens or speaks: power saving would delay it.
    esp_wifi_set_ps(WIFI_PS_NONE);
    ESP_LOGI(TAG, "joining %s", s->wifi_ssid);
}

#endif

void network_start(const settings_t *s) {
    s_events = xEventGroupCreate();
    start(s);
    xEventGroupWaitBits(s_events, GOT_ADDRESS, pdFALSE, pdTRUE, portMAX_DELAY);
}
