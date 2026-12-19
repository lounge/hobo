#include "network.h"

#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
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

static void on_wifi(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *lost = data;
        ESP_LOGW(TAG, "not on the Wi-Fi (reason %d): trying again", lost->reason);
        xEventGroupClearBits(s_events, GOT_ADDRESS);
        vTaskDelay(pdMS_TO_TICKS(1000));  // not as fast as it can, into a router refusing it
        esp_wifi_connect();
    }
}

static void start(const settings_t *s) {
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(netif, s->id);  // as the router lists it
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    // The settings are where the network is kept: Wi-Fi keeps no copy of its own to go
    // stale when the board is set up again.
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_address, NULL));
    wifi_config_t config = {0};
    strlcpy((char *)config.sta.ssid, s->wifi_ssid, sizeof(config.sta.ssid));
    strlcpy((char *)config.sta.password, s->wifi_pass, sizeof(config.sta.password));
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
