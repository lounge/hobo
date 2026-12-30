// What bindle.c takes of FreeRTOS's, for bindle_on_host.c: a tick is a millisecond. For
// sound_on_host.c it is the board's 10 ms (HOST_TICK_MS), which sound.c is not to confuse.
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef uint32_t TickType_t;
typedef int BaseType_t;
typedef unsigned UBaseType_t;

#define pdTRUE 1
#define pdFALSE 0
#ifndef HOST_TICK_MS
#define HOST_TICK_MS 1
#endif
#define pdMS_TO_TICKS(ms) ((TickType_t)((ms) / HOST_TICK_MS))
#define portMAX_DELAY ((TickType_t)0xffffffffUL)
