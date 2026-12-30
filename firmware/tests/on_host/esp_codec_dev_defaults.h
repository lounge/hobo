// What sound.c takes of esp_codec_dev's drivers, for sound_on_host.c.
#pragma once

#include <stdbool.h>

#include "driver/i2c_master.h"
#include "driver/i2s_std.h"
#include "esp_codec_dev.h"

typedef struct host_ctrl_if audio_codec_ctrl_if_t;
typedef struct host_gpio_if audio_codec_gpio_if_t;
#define ES7210_CODEC_DEFAULT_ADDR 0x80
#define ES8311_CODEC_DEFAULT_ADDR 0x30
#define ES7210_SEL_MIC1 1
#define ES7210_SEL_MIC2 2
#define ES7210_SEL_MIC3 4
#define ES7210_SEL_MIC4 8

typedef struct {
    int port;
    i2s_chan_handle_t rx_handle, tx_handle;
} audio_codec_i2s_cfg_t;
typedef struct {
    int port, addr;
    i2c_master_bus_handle_t bus_handle;
} audio_codec_i2c_cfg_t;
typedef struct {
    const audio_codec_ctrl_if_t *ctrl_if;
    int mic_selected;
} es7210_codec_cfg_t;
typedef struct {
    const audio_codec_ctrl_if_t *ctrl_if;
    const audio_codec_gpio_if_t *gpio_if;
    int codec_mode, pa_pin;
    bool use_mclk;
} es8311_codec_cfg_t;

const audio_codec_ctrl_if_t *audio_codec_new_i2c_ctrl(audio_codec_i2c_cfg_t *config);
const audio_codec_data_if_t *audio_codec_new_i2s_data(audio_codec_i2s_cfg_t *config);
const audio_codec_gpio_if_t *audio_codec_new_gpio(void);
const audio_codec_if_t *es7210_codec_new(es7210_codec_cfg_t *config);
const audio_codec_if_t *es8311_codec_new(es8311_codec_cfg_t *config);
