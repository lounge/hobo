// What bindle.c takes of ESP-IDF's, for bindle_on_host.c: its clock, the test's.
#pragma once

#include <stdint.h>

int64_t esp_timer_get_time(void);
