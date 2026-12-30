// What sound.c takes of ESP-SR's echo canceller, for sound_on_host.c.
#pragma once

#include <stdint.h>

typedef struct host_aec aec_handle_t;
typedef enum { AEC_MODE_SR_LOW_COST } aec_mode_t;

aec_handle_t *aec_create(int sample_rate, int filter_length, int channel_num, aec_mode_t mode);
void aec_process(const aec_handle_t *handle, int16_t *indata, int16_t *refdata, int16_t *outdata);
int aec_get_chunksize(const aec_handle_t *handle);
void aec_destroy(aec_handle_t *handle);
