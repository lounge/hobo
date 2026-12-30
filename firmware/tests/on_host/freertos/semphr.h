// What sound.c takes of FreeRTOS's, for sound_on_host.c: one task, so nothing to wait for.
#pragma once

#include "freertos/FreeRTOS.h"

typedef struct {
    bool taken;
} StaticSemaphore_t;
typedef StaticSemaphore_t *SemaphoreHandle_t;

SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *storage);
BaseType_t xSemaphoreTake(SemaphoreHandle_t lock, TickType_t wait);
BaseType_t xSemaphoreGive(SemaphoreHandle_t lock);
