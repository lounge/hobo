// What bindle.c takes of ESP-IDF's, for bindle_on_host.c: each line as the board logs it, but
// for the time, which here passes only when the test says so.
#pragma once

void host_log(char level, const char *tag, const char *format, ...)
    __attribute__((format(printf, 3, 4)));

#define ESP_LOGE(tag, format, ...) host_log('E', tag, format, ##__VA_ARGS__)
#define ESP_LOGW(tag, format, ...) host_log('W', tag, format, ##__VA_ARGS__)
#define ESP_LOGI(tag, format, ...) host_log('I', tag, format, ##__VA_ARGS__)
#define ESP_LOGD(tag, format, ...) host_log('D', tag, format, ##__VA_ARGS__)
