// What sound.c takes of esp_codec_dev, for sound_on_host.c.
#pragma once

#include <stdint.h>

typedef struct host_codec *esp_codec_dev_handle_t;
typedef struct host_codec_if audio_codec_if_t;
typedef struct host_data_if audio_codec_data_if_t;
#define ESP_CODEC_DEV_OK 0
#define ESP_CODEC_DEV_DRV_ERR (-1)
#define ESP_CODEC_DEV_TYPE_IN 1
#define ESP_CODEC_DEV_TYPE_OUT 2
#define ESP_CODEC_DEV_WORK_MODE_DAC 2
#define ESP_CODEC_DEV_MAKE_CHANNEL_MASK(channel) ((uint16_t)1 << (channel))

typedef struct {
    int sample_rate, channel, bits_per_sample;
} esp_codec_dev_sample_info_t;
typedef struct {
    int dev_type;
    const audio_codec_if_t *codec_if;
    const audio_codec_data_if_t *data_if;
} esp_codec_dev_cfg_t;

esp_codec_dev_handle_t esp_codec_dev_new(esp_codec_dev_cfg_t *config);
int esp_codec_dev_open(esp_codec_dev_handle_t handle, esp_codec_dev_sample_info_t *info);
int esp_codec_dev_close(esp_codec_dev_handle_t handle);
int esp_codec_dev_set_in_channel_gain(esp_codec_dev_handle_t handle, uint16_t mask, float db);
int esp_codec_dev_set_out_vol(esp_codec_dev_handle_t handle, int volume);
