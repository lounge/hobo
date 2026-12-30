// What bindle.c takes of FreeRTOS's, for bindle_on_host.c: one task, the bindle's, whose
// waits are where the test says what happens next.
#pragma once

#include "freertos/FreeRTOS.h"

typedef struct host_task *TaskHandle_t;

TaskHandle_t xTaskGetHandle(const char *name);
TaskHandle_t xTaskGetCurrentTaskHandle(void);
UBaseType_t uxTaskGetStackHighWaterMark(TaskHandle_t task);
uint32_t ulTaskNotifyTake(BaseType_t clear, TickType_t wait);
void vTaskSuspend(TaskHandle_t task);
void vTaskDelay(TickType_t ticks);
