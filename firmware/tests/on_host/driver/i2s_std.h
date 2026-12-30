// What sound.c takes of ESP-IDF's I2S driver, for sound_on_host.c. Its waits are in
// milliseconds, as the driver's are.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

typedef struct host_i2s_chan *i2s_chan_handle_t;
#define I2S_NUM_1 1
#define I2S_ROLE_MASTER 0
#define I2S_DATA_BIT_WIDTH_32BIT 32
#define I2S_SLOT_MODE_STEREO 2

typedef struct {
    int id, role, dma_desc_num, dma_frame_num;
    bool auto_clear;
} i2s_chan_config_t;
typedef struct {
    int rate;
} i2s_std_clk_config_t;
typedef struct {
    int bits, mode;
} i2s_std_slot_config_t;
typedef struct {
    int mclk, bclk, ws, dout, din;
} i2s_std_gpio_config_t;
typedef struct {
    i2s_std_clk_config_t clk_cfg;
    i2s_std_slot_config_t slot_cfg;
    i2s_std_gpio_config_t gpio_cfg;
} i2s_std_config_t;
#define I2S_CHANNEL_DEFAULT_CONFIG(port, as) {.id = (port), .role = (as)}
#define I2S_STD_CLK_DEFAULT_CONFIG(hz) {.rate = (hz)}
#define I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(width, slots) {.bits = (width), .mode = (slots)}

esp_err_t i2s_new_channel(const i2s_chan_config_t *config, i2s_chan_handle_t *tx,
                          i2s_chan_handle_t *rx);
esp_err_t i2s_channel_init_std_mode(i2s_chan_handle_t handle, const i2s_std_config_t *config);
esp_err_t i2s_channel_read(i2s_chan_handle_t handle, void *dest, size_t size, size_t *bytes_read,
                           uint32_t timeout_ms);
esp_err_t i2s_channel_write(i2s_chan_handle_t handle, const void *src, size_t size,
                            size_t *bytes_written, uint32_t timeout_ms);
