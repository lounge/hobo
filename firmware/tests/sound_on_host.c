// main/sound.c on this machine, with stand-ins for its chips and drivers
// (test_firmware_sound.py): what a board does when a read fails, or a codec does not answer,
// which a working one does not show. Built with the address sanitizer. Told what happens a
// line at a time:
//
//   start CHUNK        sound_start, the echo canceller taking CHUNK samples at a time (0: none)
//   listen N           N frames, each said as "frame FIRST LAST", and "broken" where what is
//                      in it does not run on: the microphone hears 1, 2, 3... and the
//                      loopback 0
//   fail N             the Nth read from here on fails
//   lost CHIP          CHIP (es7210, es8311) does not answer; "found CHIP": it does again
//   refuse CHIP        CHIP's next opening fails
//   play RATE SAMPLES  sound_play, all at 1000; "over": sound_played_out
//   wait MS            time passes
//
// It says what is done to the codecs and how much was written to the speaker, and logs as
// the board does.

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/i2c_master.h"
#include "driver/i2s_std.h"
#include "esp_aec.h"
#include "esp_codec_dev_defaults.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "sound.h"

#define DMA_BUFFER_MS 15  // sound.c's DMA_FRAMES at its rate: how often one comes

typedef struct host_codec {
    const char *name;
    int address;
    bool lost, refuses, open, works;
} codec_t;

static codec_t s_adc = {.name = "es7210", .address = 0x40};
static codec_t s_dac = {.name = "es8311", .address = 0x18};
static int64_t s_now_us;
static int s_fails_in;  // reads until one fails: 0 for none
static int s_chunk, s_next = 1;
static size_t s_written;

void host_log(char level, const char *tag, const char *format, ...) {
    va_list args;
    va_start(args, format);
    printf("%c %s: ", level, tag);
    vprintf(format, args);
    printf("\n");
    va_end(args);
}

const char *esp_err_to_name(esp_err_t err) {
    return err == ESP_ERR_TIMEOUT ? "ESP_ERR_TIMEOUT" : err ? "ESP_ERR" : "ESP_OK";
}

int64_t esp_timer_get_time(void) {
    return s_now_us;
}

void vTaskDelay(TickType_t ticks) {
    s_now_us += (int64_t)ticks * HOST_TICK_MS * 1000;
}

SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *storage) {
    storage->taken = false;
    return storage;
}

BaseType_t xSemaphoreTake(SemaphoreHandle_t lock, TickType_t wait) {
    (void)wait;
    if (lock->taken) {
        printf("deadlock\n");
        exit(4);
    }
    return lock->taken = true;
}

BaseType_t xSemaphoreGive(SemaphoreHandle_t lock) {
    lock->taken = false;
    return pdTRUE;
}

size_t heap_caps_get_free_size(uint32_t caps) {
    (void)caps;
    return 100000;
}

void *heap_caps_calloc(size_t n, size_t size, uint32_t caps) {
    (void)caps;
    return calloc(n, size);
}

void *heap_caps_aligned_alloc(size_t alignment, size_t size, uint32_t caps) {
    (void)alignment, (void)caps;
    return malloc(size);  // exactly as long as asked for, for the sanitizer
}

void heap_caps_free(void *ptr) {
    free(ptr);
}

static char s_handle;  // for what is only passed along

esp_err_t i2c_new_master_bus(const i2c_master_bus_config_t *config, i2c_master_bus_handle_t *bus) {
    (void)config;
    *bus = (i2c_master_bus_handle_t)&s_handle;
    return ESP_OK;
}

esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t bus, const i2c_device_config_t *config,
                                    i2c_master_dev_handle_t *dev) {
    (void)bus, (void)config;
    *dev = (i2c_master_dev_handle_t)&s_handle;
    return ESP_OK;
}

esp_err_t i2c_master_probe(i2c_master_bus_handle_t bus, uint16_t address, int timeout_ms) {
    (void)bus, (void)timeout_ms;
    const codec_t *codec = address == s_adc.address ? &s_adc : &s_dac;
    return codec->address == address && !codec->lost ? ESP_OK : ESP_ERR_NOT_FOUND;
}

esp_err_t i2c_master_transmit(i2c_master_dev_handle_t dev, const uint8_t *write, size_t size,
                              int timeout_ms) {
    (void)dev, (void)write, (void)size, (void)timeout_ms;
    return ESP_OK;
}

esp_err_t i2c_master_transmit_receive(i2c_master_dev_handle_t dev, const uint8_t *write,
                                      size_t write_size, uint8_t *read, size_t read_size,
                                      int timeout_ms) {
    (void)dev, (void)write, (void)write_size, (void)timeout_ms;
    memset(read, 0, read_size);
    return ESP_OK;
}

esp_err_t i2s_new_channel(const i2s_chan_config_t *config, i2s_chan_handle_t *tx,
                          i2s_chan_handle_t *rx) {
    (void)config;
    *tx = *rx = (i2s_chan_handle_t)&s_handle;
    return ESP_OK;
}

esp_err_t i2s_channel_init_std_mode(i2s_chan_handle_t handle, const i2s_std_config_t *config) {
    (void)handle, (void)config;
    return ESP_OK;
}

// As the driver waits for each of its buffers: the milliseconds it is given in ticks, the
// first of which may be all but over.
static bool waits_long_enough(uint32_t timeout_ms) {
    int ticks = (int)pdMS_TO_TICKS(timeout_ms);
    return (ticks - 1) * HOST_TICK_MS >= DMA_BUFFER_MS;
}

esp_err_t i2s_channel_read(i2s_chan_handle_t handle, void *dest, size_t size, size_t *bytes_read,
                           uint32_t timeout_ms) {
    (void)handle;
    *bytes_read = 0;
    if ((s_fails_in && !--s_fails_in) || !waits_long_enough(timeout_ms)) {
        return ESP_ERR_TIMEOUT;
    }
    int16_t *inputs = dest;
    for (size_t i = 0; i < size / sizeof(int16_t); i += 4) {
        inputs[i] = inputs[i + 2] = inputs[i + 3] = 0;
        inputs[i + 1] = (int16_t)s_next;  // the first microphone's place (sound.c)
        s_next = s_next % 30000 + 1;
    }
    *bytes_read = size;
    s_now_us += (int64_t)(size / 8) * 1000000 / MIC_RATE;
    return ESP_OK;
}

esp_err_t i2s_channel_write(i2s_chan_handle_t handle, const void *src, size_t size,
                            size_t *bytes_written, uint32_t timeout_ms) {
    (void)handle, (void)src;
    if (!waits_long_enough(timeout_ms)) {
        return ESP_ERR_TIMEOUT;
    }
    s_written += size / 8;
    *bytes_written = size;
    return ESP_OK;
}

struct host_aec {
    int chunk;
};

aec_handle_t *aec_create(int sample_rate, int filter_length, int channel_num, aec_mode_t mode) {
    (void)sample_rate, (void)filter_length, (void)channel_num, (void)mode;
    static aec_handle_t aec;
    aec.chunk = s_chunk;
    return s_chunk ? &aec : NULL;
}

void aec_process(const aec_handle_t *handle, int16_t *indata, int16_t *refdata, int16_t *outdata) {
    (void)refdata;
    memcpy(outdata, indata, (size_t)handle->chunk * sizeof(int16_t));
}

int aec_get_chunksize(const aec_handle_t *handle) {
    return handle->chunk;
}

void aec_destroy(aec_handle_t *handle) {
    (void)handle;
}

const audio_codec_ctrl_if_t *audio_codec_new_i2c_ctrl(audio_codec_i2c_cfg_t *config) {
    (void)config;
    return (const audio_codec_ctrl_if_t *)&s_handle;
}

const audio_codec_data_if_t *audio_codec_new_i2s_data(audio_codec_i2s_cfg_t *config) {
    (void)config;
    return (const audio_codec_data_if_t *)&s_handle;
}

const audio_codec_gpio_if_t *audio_codec_new_gpio(void) {
    return (const audio_codec_gpio_if_t *)&s_handle;
}

// Each is its own driver: none for a codec that does not answer, as esp_codec_dev has it.
const audio_codec_if_t *es7210_codec_new(es7210_codec_cfg_t *config) {
    (void)config;
    return s_adc.lost ? NULL : (const audio_codec_if_t *)&s_adc;
}

const audio_codec_if_t *es8311_codec_new(es8311_codec_cfg_t *config) {
    (void)config;
    return s_dac.lost ? NULL : (const audio_codec_if_t *)&s_dac;
}

esp_codec_dev_handle_t esp_codec_dev_new(esp_codec_dev_cfg_t *config) {
    return (esp_codec_dev_handle_t)config->codec_if;
}

int esp_codec_dev_open(esp_codec_dev_handle_t codec, esp_codec_dev_sample_info_t *info) {
    (void)info;
    if (codec->open) {
        return ESP_CODEC_DEV_OK;  // and nothing is set up: as esp_codec_dev does
    }
    codec->open = true;  // before it is known to be, as well
    codec->works = !codec->refuses;
    codec->refuses = false;
    printf("%s %s\n", codec->name, codec->works ? "opened" : "refused");
    return codec->works ? ESP_CODEC_DEV_OK : ESP_CODEC_DEV_DRV_ERR;
}

int esp_codec_dev_close(esp_codec_dev_handle_t codec) {
    codec->open = codec->works = false;
    return ESP_CODEC_DEV_OK;
}

int esp_codec_dev_set_in_channel_gain(esp_codec_dev_handle_t codec, uint16_t mask, float db) {
    for (int input = 0; input < 4; input++) {
        if (mask & (1 << input)) {
            printf("%s MIC%d at %.0f dB\n", codec->name, input + 1, (double)db);
        }
    }
    return ESP_CODEC_DEV_OK;
}

int esp_codec_dev_set_out_vol(esp_codec_dev_handle_t codec, int volume) {
    (void)codec, (void)volume;
    return ESP_CODEC_DEV_OK;
}

static void listen(int frames) {
    static int16_t frame[MIC_FRAME_SAMPLES];
    while (frames--) {
        sound_listen(frame);
        bool whole = true;
        for (int i = 1; i < MIC_FRAME_SAMPLES; i++) {
            // Quiet, then what was heard, each sample after the one before.
            whole = whole && (frame[i] == frame[i - 1] % 30000 + 1 || !frame[i - 1]);
        }
        printf("frame %d %d%s\n", frame[0], frame[MIC_FRAME_SAMPLES - 1], whole ? "" : " broken");
    }
}

static void play(int rate, int samples) {
    int16_t *pcm = malloc((size_t)samples * sizeof(int16_t));
    for (int i = 0; i < samples; i++) {
        pcm[i] = 1000;
    }
    sound_play(pcm, (size_t)samples, rate);
    free(pcm);
}

int main(void) {
    static settings_t settings = {.mic_gain = 33, .loopback_gain = 12, .volume = 60};
    char line[80], word[16];
    while (fgets(line, sizeof(line), stdin)) {
        int a = 0, b = 0;
        sscanf(line, "%*s %d %d", &a, &b);
        sscanf(line, "%*s %15s", word);
        codec_t *codec = strcmp(word, "es7210") ? &s_dac : &s_adc;
        if (!strncmp(line, "start", 5)) {
            s_chunk = a;
            sound_start(&settings);
        } else if (!strncmp(line, "listen", 6)) {
            listen(a);
        } else if (!strncmp(line, "fail", 4)) {
            s_fails_in = a;
        } else if (!strncmp(line, "lost", 4)) {
            codec->lost = true;
        } else if (!strncmp(line, "found", 5)) {
            codec->lost = false;
        } else if (!strncmp(line, "refuse", 6)) {
            codec->refuses = true;
        } else if (!strncmp(line, "play", 4)) {
            play(a, b);
        } else if (!strncmp(line, "over", 4)) {
            sound_played_out();
            printf("written %zu, speaker %s\n", s_written, s_dac.works ? "works" : "silent");
            s_written = 0;
        } else if (!strncmp(line, "wait", 4)) {
            s_now_us += (int64_t)a * 1000;
        } else {
            printf("what is %s", line);
            return 2;
        }
    }
    return 0;
}
