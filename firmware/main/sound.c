// The board's microphones and speaker (sound.h), on the Waveshare ESP32-S3-Audio-Board: an
// ES7210 hears its two microphones, and an ES8311 drives its speaker through an NS4150B
// amplifier. Written from Waveshare's schematic (V1.1) and its demo code (factory_01's
// hardeware_driver/bsp_board.c) before a board was to hand: run on none yet. Where it only
// follows the demo, it says so; the log says what a board needs tuned (heard_echo), and
// hobo-board-setup tunes it, with no new firmware (`mic_gain`, `loopback_gain`, `volume`).
//
// Both go over one I2S port at 16 kHz, as the demo has them: the ESP32-S3 the master, in
// Philips mode with two 32-bit slots, inside which the ES7210 sends its four inputs as
// 16-bit TDM, and from which the ES8311 takes the top half of each. One rate both ways, as
// echo cancelling takes what the microphone heard and what the speaker played at one, and
// the board's clocks are shared: what the speaker is given, at 24 kHz, is resampled to it
// (resample.c), which loses what lies above 7 kHz.
//
// The board feeds the ES8311's output back into the ES7210's third input, through a divider
// (the schematic's "AEC"): what the speaker played, in step with what the microphones heard.
// ESP-SR's echo canceller takes it out of the first microphone, which is what the bindle
// hears. The second is left unused, as the Mac bindle has one.
//
// What stops working is opened again, as the Mac bindle's microphone is: a read that never
// comes, or 2 s of exact quiet, which a working microphone never hears.

#include <math.h>
#include <string.h>

#include "driver/i2c_master.h"
#include "driver/i2s_std.h"
#include "esp_aec.h"
#include "esp_codec_dev.h"
#include "esp_codec_dev_defaults.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "resample.h"
#include "sound.h"

static const char *TAG = "sound";

// The board's lines, from the schematic's GPIO table; GPIO 10 and 11 are for I2C alone.
#define I2C_PORT I2C_NUM_0
#define PIN_SCL GPIO_NUM_10
#define PIN_SDA GPIO_NUM_11
#define I2S_PORT I2S_NUM_1  // the demo's
#define PIN_MCLK GPIO_NUM_12
#define PIN_BCLK GPIO_NUM_13
#define PIN_WS GPIO_NUM_14
#define PIN_FROM_ADC GPIO_NUM_15  // the ES7210's SDOUT1: its SDOUT2 is not wired
#define PIN_TO_DAC GPIO_NUM_16    // the ES8311's DSDIN
#define I2C_WAIT_MS 100

// The amplifier is switched by the TCA9555 I/O expander on the same I2C bus, at 0x20: its
// P10 ("EXIO8") drives the NS4150B's CTRL, which a resistor holds low, off, until it does.
// The rest of its pins are the keys, the camera's and a screen's, which this leaves as they
// are: inputs, as the expander starts.
#define EXPANDER_ADDRESS 0x20
#define EXPANDER_OUTPUT_1 0x03  // port 1's levels, as an output drives them
#define EXPANDER_CONFIG_1 0x07  // port 1's directions: 1 an input, 0 an output
#define AMPLIFIER_PIN 0         // P10

#define RATE MIC_RATE
// The four inputs in each frame as they come, read as 16-bit words (the ES7210's TDM, two
// to each 32-bit slot, the chip's little-endian): the speaker's loopback, the first
// microphone, the fourth input, which is not wired, and the second. Waveshare's demo gives
// ESP-SR "RMNM" for them, which this follows.
#define INPUTS 4
#define REFERENCE 0
#define MICROPHONE 1
// Which of the ES7210's inputs (MIC1 is 0) comes in each place: the loopback is its MIC3, and
// each has a gain of its own, which is set by the input and not by its place.
static const uint8_t s_input_at[INPUTS] = {2, 0, 3, 1};

// The DMA's buffers, both ways: 15 ms each, 90 ms in all, which the speaker is ahead of what
// it plays by at most, and the microphone behind what it hears.
#define DMA_BUFFERS 6
#define DMA_FRAMES 240
#define READ_FRAMES 320  // read 20 ms at a time: four to a frame of the microphone's
#define READ_WAIT_MS 200  // and a read not come in this time is a microphone that stopped
#define WRITE_SAMPLES 160  // the speaker's, 10 ms at a time
#define QUIET_FRAMES 25   // 2 s of a microphone hearing nothing at all
// Opened again at most this often: not as fast as it can, at a chip that does not answer,
// nor at one that answers and then sends nothing.
#define OPEN_AGAIN_US (5000 * 1000LL)

// ESP-SR's echo canceller: as it recommends, for speech to be recognised, at 4 steps long.
#define AEC_FILTER 4

// A sound the speaker played, from the loopback's level: above this, -50 dBFS, it sounded.
#define SOUNDED_RMS 100
#define ECHO_LEAST_FRAMES 6  // and what echo cancelling did is said for 0.5 s of it or more
#define CLIPPED 32000  // a sample this loud, or louder, is taken for one clipped

static i2c_master_bus_handle_t s_i2c;
static i2c_master_dev_handle_t s_expander;
static i2s_chan_handle_t s_tx, s_rx;
// How the codecs are spoken to, and the codecs: NULL until each has answered (find_codecs).
static const audio_codec_ctrl_if_t *s_in_ctrl, *s_out_ctrl;
static const audio_codec_data_if_t *s_in_data, *s_out_data;
static const audio_codec_gpio_if_t *s_gpio;
static esp_codec_dev_handle_t s_in, s_out;
// As the settings say, from sound_start on: the ES7210's gains in dB, the microphones' and
// the loopback's, and the ES8311's volume of 100. The demo's 30 dB for each input, and 60,
// -20 dB, as it starts, are the defaults. The loopback comes through its divider at about
// -24 dB of the speaker's signal, so with the speaker loud enough it could clip at the same
// gain as the microphones: the log says how loud each came (heard_echo).
static float s_mic_gain, s_loopback_gain;
static int s_volume;

// Under s_lock: whether the codecs are open, and the speaker's writes, which must not come
// while the microphone's task opens them again.
static SemaphoreHandle_t s_lock;
static StaticSemaphore_t s_lock_storage;
static bool s_open;
static int64_t s_open_at;  // when they may be opened again

// The microphone's task's.
static int16_t s_read[READ_FRAMES * INPUTS];
static int s_quiet;  // frames in a row heard as exact quiet
static aec_handle_t *s_aec;
static int s_chunk;  // samples the echo canceller takes at a time
static int16_t *s_mic, *s_ref, *s_cleaned;  // a chunk each, aligned as it asks
static int s_gathered;
// What it has cleaned and the bindle has not yet been given: room for a frame and two
// chunks, one more than a frame can leave over and one that comes in with it.
static int16_t *s_ready;
static int s_ready_count;

// What echo cancelling did, while the speaker sounded: said once it falls quiet.
typedef struct {
    float heard, left;  // the microphone's energy, and what was left of it
    int frames;
    int loudest_heard, loudest_played;
} echo_t;
static echo_t s_echo;

// The speaker's task's.
static resample_t s_resample;
static int s_from;  // the rate s_resample starts from: 0 to start it afresh
static int16_t s_resampled[1024];
static int32_t s_slots[WRITE_SAMPLES * 2];
static int64_t s_played_at;  // when the speaker will have played what it was given, µs
static size_t s_played;      // samples it was given since it last played out
static bool s_failed;        // a write that failed, said once until it plays out

static int64_t now_us(void) {
    return esp_timer_get_time();
}

// Set one of the expander's port 1 bits, keeping the rest as they are.
static esp_err_t expander_set(uint8_t reg, int bit, bool on) {
    uint8_t value;
    esp_err_t err = i2c_master_transmit_receive(s_expander, &reg, 1, &value, 1, I2C_WAIT_MS);
    if (err != ESP_OK) {
        return err;
    }
    value = on ? value | (uint8_t)(1 << bit) : value & (uint8_t)~(1 << bit);
    const uint8_t write[] = {reg, value};
    return i2c_master_transmit(s_expander, write, sizeof(write), I2C_WAIT_MS);
}

static void amplifier(bool on) {
    // The level first, then the direction: made an output, the pin drives the level just
    // set, never the one before.
    esp_err_t err = expander_set(EXPANDER_OUTPUT_1, AMPLIFIER_PIN, on);
    if (err == ESP_OK) {
        err = expander_set(EXPANDER_CONFIG_1, AMPLIFIER_PIN, false);
    }
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "the amplifier was not switched %s (the I/O expander at 0x%02x: %s): "
                 "the speaker %s", on ? "on" : "off", EXPANDER_ADDRESS, esp_err_to_name(err),
                 on ? "may stay silent" : "may hiss");
    }
}

// Under s_lock.
static void close_codecs(void) {
    if (s_open) {
        amplifier(false);
        esp_codec_dev_close(s_out);
        esp_codec_dev_close(s_in);
        s_open = false;
    }
}

// Whether the chip at `address`, as esp_codec_dev has it (the 7 bits and a 0), answers.
static bool answers(const char *chip, uint8_t address) {
    esp_err_t err = i2c_master_probe(s_i2c, address >> 1, I2C_WAIT_MS);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "the %s does not answer at 0x%02x on the I2C bus, SDA %d and SCL %d (%s): "
                 "trying again", chip, address >> 1, PIN_SDA, PIN_SCL, esp_err_to_name(err));
    }
    return err == ESP_OK;
}

// Under s_lock. esp_codec_dev writes to a codec as it makes its driver, and gives none for
// one that does not answer: so made here, as they are opened, until both have. Taken for
// want of memory at startup, a chip without power started the board over and over.
static bool find_codecs(void) {
    if (!s_in && answers("microphones' ES7210", ES7210_CODEC_DEFAULT_ADDR)) {
        es7210_codec_cfg_t adc = {
            .ctrl_if = s_in_ctrl,
            .mic_selected = ES7210_SEL_MIC1 | ES7210_SEL_MIC2 | ES7210_SEL_MIC3
                            | ES7210_SEL_MIC4,
        };
        esp_codec_dev_cfg_t in = {.dev_type = ESP_CODEC_DEV_TYPE_IN,
                                  .codec_if = es7210_codec_new(&adc),
                                  .data_if = s_in_data};
        s_in = in.codec_if ? esp_codec_dev_new(&in) : NULL;
    }
    if (!s_out && answers("speaker's ES8311", ES8311_CODEC_DEFAULT_ADDR)) {
        es8311_codec_cfg_t dac = {
            .ctrl_if = s_out_ctrl,
            .gpio_if = s_gpio,
            .codec_mode = ESP_CODEC_DEV_WORK_MODE_DAC,
            .pa_pin = -1,  // the amplifier is the expander's (amplifier)
            .use_mclk = false,  // clocked by BCLK, as in the demo
        };
        esp_codec_dev_cfg_t out = {.dev_type = ESP_CODEC_DEV_TYPE_OUT,
                                   .codec_if = es8311_codec_new(&dac),
                                   .data_if = s_out_data};
        s_out = out.codec_if ? esp_codec_dev_new(&out) : NULL;
    }
    return s_in && s_out;
}

// Under s_lock. As the demo does it: the microphones first, each at 16 kHz in two 32-bit
// channels, which the ES7210's driver makes its 16-bit TDM of, with all four inputs chosen.
static bool open_codecs(void) {
    if (!find_codecs()) {
        return false;
    }
    esp_codec_dev_sample_info_t in = {.sample_rate = RATE, .channel = 2, .bits_per_sample = 32};
    int err = esp_codec_dev_open(s_in, &in);
    if (err != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "the microphones' ES7210 did not start (%d): trying again", err);
        // Closed, though it did not open: esp_codec_dev takes one that failed as open, and
        // the next try would say it had worked and set nothing up.
        esp_codec_dev_close(s_in);
        return false;
    }
    for (int input = 0; input < INPUTS; input++) {
        esp_codec_dev_set_in_channel_gain(s_in, ESP_CODEC_DEV_MAKE_CHANNEL_MASK(s_input_at[input]),
                                          input == REFERENCE ? s_loopback_gain : s_mic_gain);
    }
    esp_codec_dev_set_out_vol(s_out, s_volume);
    esp_codec_dev_sample_info_t out = {.sample_rate = RATE, .channel = 2, .bits_per_sample = 32};
    err = esp_codec_dev_open(s_out, &out);
    if (err != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "the speaker's ES8311 did not start (%d): trying again", err);
        esp_codec_dev_close(s_out);  // as above
        esp_codec_dev_close(s_in);
        return false;
    }
    amplifier(true);  // once the codec is steady, or it would pop
    s_open = true;
    return true;
}

static bool open_again(const char *why) {
    if (now_us() < s_open_at) {
        return false;
    }
    if (why) {
        ESP_LOGW(TAG, "%s: opening the microphones and speaker again", why);
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    close_codecs();
    bool opened = open_codecs();
    xSemaphoreGive(s_lock);
    s_open_at = now_us() + OPEN_AGAIN_US;
    s_quiet = 0;
    return opened;
}

// Quiet, at a microphone's pace, for what it did not hear: the bindle goes on as if it had.
static void quiet_frame(int16_t frame[MIC_FRAME_SAMPLES]) {
    memset(frame, 0, MIC_FRAME_BYTES);
    vTaskDelay(pdMS_TO_TICKS(1000 * MIC_FRAME_SAMPLES / RATE));
}

// Start gathering frames afresh. A frame is given out of what is cleaned a chunk at a time:
// when chunks do not fill one exactly, a chunk of quiet first, so that there is always a
// frame's worth. After a frame cut short as well: what had come of it stayed, and the next
// whole one went past the end of s_ready.
static void gather_afresh(void) {
    if (s_aec) {
        s_gathered = 0;
        s_ready_count = MIC_FRAME_SAMPLES % s_chunk ? s_chunk : 0;
        memset(s_ready, 0, (size_t)s_ready_count * sizeof(int16_t));
    }
}

static void start_aec(void) {
    size_t inside = heap_caps_get_free_size(MALLOC_CAP_INTERNAL);
    size_t psram = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
    s_aec = aec_create(RATE, AEC_FILTER, 1, AEC_MODE_SR_LOW_COST);
    s_chunk = s_aec ? aec_get_chunksize(s_aec) : 0;
    if (s_chunk > 0) {
        size_t bytes = (size_t)s_chunk * sizeof(int16_t);
        s_mic = heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        s_ref = heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        s_cleaned = heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        s_ready = heap_caps_calloc(1, MIC_FRAME_BYTES + 2 * bytes,
                                   MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);  // quiet
    }
    if (!s_mic || !s_ref || !s_cleaned || !s_ready) {
        // As the Mac bindle does without its echo canceller: it hears over a reply only for
        // the wake word, and sends nothing of it to Hobo (sound_cancels_echo).
        ESP_LOGE(TAG, "no echo cancelling (%d samples at a time): \"stop\" over a reply goes "
                 "unheard", s_chunk);
        if (s_aec) {
            aec_destroy(s_aec);
        }
        heap_caps_free(s_mic);
        heap_caps_free(s_ref);
        heap_caps_free(s_cleaned);
        heap_caps_free(s_ready);
        s_aec = NULL;
        return;
    }
    gather_afresh();
    ESP_LOGI(TAG, "echo cancelling, %d samples at a time, in %u bytes inside and %u in PSRAM",
             s_chunk, (unsigned)(inside - heap_caps_get_free_size(MALLOC_CAP_INTERNAL)),
             (unsigned)(psram - heap_caps_get_free_size(MALLOC_CAP_SPIRAM)));
}

void sound_start(const settings_t *s) {
    s_mic_gain = s->mic_gain;
    s_loopback_gain = s->loopback_gain;
    s_volume = s->volume;
    s_lock = xSemaphoreCreateMutexStatic(&s_lock_storage);
    const i2c_master_bus_config_t bus = {
        .i2c_port = I2C_PORT,
        .sda_io_num = PIN_SDA,
        .scl_io_num = PIN_SCL,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,  // the board's own 2.2k are there as well
    };
    ESP_ERROR_CHECK(i2c_new_master_bus(&bus, &s_i2c));
    const i2c_device_config_t expander = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = EXPANDER_ADDRESS,
        .scl_speed_hz = 100000,
    };
    ESP_ERROR_CHECK(i2c_master_bus_add_device(s_i2c, &expander, &s_expander));

    // Both ways on one port, sending quiet when the speaker is given nothing: without
    // auto_clear, the DMA plays its last buffer over and over.
    i2s_chan_config_t channels = I2S_CHANNEL_DEFAULT_CONFIG(I2S_PORT, I2S_ROLE_MASTER);
    channels.dma_desc_num = DMA_BUFFERS;
    channels.dma_frame_num = DMA_FRAMES;
    channels.auto_clear = true;
    ESP_ERROR_CHECK(i2s_new_channel(&channels, &s_tx, &s_rx));
    const i2s_std_config_t std = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(RATE),  // MCLK 256 times the rate, 4.096 MHz
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT,
                                                        I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {.mclk = PIN_MCLK, .bclk = PIN_BCLK, .ws = PIN_WS, .dout = PIN_TO_DAC,
                     .din = PIN_FROM_ADC},
    };
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_tx, &std));
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_rx, &std));

    // The codecs as esp_codec_dev drives them, each by its own data interface on the one
    // port, which it pairs to keep their clocks the same, as in the demo.
    audio_codec_i2s_cfg_t in_data = {.port = I2S_PORT, .rx_handle = s_rx};
    audio_codec_i2s_cfg_t out_data = {.port = I2S_PORT, .tx_handle = s_tx};
    audio_codec_i2c_cfg_t in_ctrl = {.port = I2C_PORT, .addr = ES7210_CODEC_DEFAULT_ADDR,
                                     .bus_handle = s_i2c};
    audio_codec_i2c_cfg_t out_ctrl = {.port = I2C_PORT, .addr = ES8311_CODEC_DEFAULT_ADDR,
                                      .bus_handle = s_i2c};
    s_in_ctrl = audio_codec_new_i2c_ctrl(&in_ctrl);
    s_out_ctrl = audio_codec_new_i2c_ctrl(&out_ctrl);
    s_in_data = audio_codec_new_i2s_data(&in_data);
    s_out_data = audio_codec_new_i2s_data(&out_data);
    s_gpio = audio_codec_new_gpio();
    if (!s_in_ctrl || !s_out_ctrl || !s_in_data || !s_out_data || !s_gpio) {
        ESP_LOGE(TAG, "no memory for the codecs' drivers");
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    start_aec();
    // Opened here, and if they do not answer yet, again and again from the microphone's
    // task (sound_listen), as for one that stops.
    open_again(NULL);
}

// What echo cancelling did, while the speaker sounded, said once it falls quiet: how much
// of the speaker's sound it took out of the microphone, and how loud each came, as a board
// is tuned by (hobo-board-setup's --mic-gain, --loopback-gain and --volume). Someone
// talking over the speaker counts as left in.
static void heard_echo(float heard, float left, float played, int loudest_heard,
                       int loudest_played) {
    if (played / MIC_FRAME_SAMPLES > (float)SOUNDED_RMS * SOUNDED_RMS) {
        s_echo.heard += heard;
        s_echo.left += left;
        s_echo.frames++;
        s_echo.loudest_heard = loudest_heard > s_echo.loudest_heard ? loudest_heard
                                                                    : s_echo.loudest_heard;
        s_echo.loudest_played = loudest_played > s_echo.loudest_played
                                    ? loudest_played : s_echo.loudest_played;
        return;
    }
    if (s_echo.frames >= ECHO_LEAST_FRAMES) {
        const float most = 32767;
        ESP_LOGI(TAG, "over %.1f s of the speaker: echo cancelling took the microphone %.1f dB "
                 "down; at their loudest, the microphone %.1f dBFS and the loopback %.1f%s%s",
                 (double)s_echo.frames * MIC_FRAME_SAMPLES / RATE,
                 (double)(10 * log10f(s_echo.heard / (s_echo.left + 1))),
                 (double)(20 * log10f(s_echo.loudest_heard / most + 1e-9f)),
                 (double)(20 * log10f(s_echo.loudest_played / most + 1e-9f)),
                 s_echo.loudest_heard >= CLIPPED
                     ? "; the microphone clipped: less --mic-gain, or --volume" : "",
                 s_echo.loudest_played >= CLIPPED
                     ? "; the loopback clipped: less --loopback-gain, or --volume" : "");
    }
    memset(&s_echo, 0, sizeof(s_echo));
}

void sound_listen(int16_t frame[MIC_FRAME_SAMPLES]) {
    if (!s_open && !open_again(NULL)) {
        quiet_frame(frame);
        return;
    }
    float heard = 0, left = 0, played = 0;
    int loudest_heard = 0, loudest_played = 0;
    bool quiet = true;
    int16_t *out = frame;
    for (int piece = 0; piece < MIC_FRAME_SAMPLES / READ_FRAMES; piece++) {
        size_t got = 0;
        // In milliseconds, not ticks: a wait of 20 ms, for buffers that come every 15, ran
        // out again and again.
        esp_err_t err = i2s_channel_read(s_rx, s_read, sizeof(s_read), &got, READ_WAIT_MS);
        if (err != ESP_OK || got != sizeof(s_read)) {
            gather_afresh();
            open_again("the microphones stopped sending");
            quiet_frame(frame);
            return;
        }
        for (int i = 0; i < READ_FRAMES; i++) {
            int16_t mic = s_read[i * INPUTS + MICROPHONE];
            int16_t ref = s_read[i * INPUTS + REFERENCE];
            quiet = quiet && !mic;
            heard += (float)mic * mic;
            played += (float)ref * ref;
            int m = mic < 0 ? -mic : mic, r = ref < 0 ? -ref : ref;
            loudest_heard = m > loudest_heard ? m : loudest_heard;
            loudest_played = r > loudest_played ? r : loudest_played;
            if (!s_aec) {
                *out++ = mic;
                continue;
            }
            s_mic[s_gathered] = mic;
            s_ref[s_gathered] = ref;
            if (++s_gathered == s_chunk) {
                aec_process(s_aec, s_mic, s_ref, s_cleaned);
                memcpy(s_ready + s_ready_count, s_cleaned, (size_t)s_chunk * sizeof(int16_t));
                s_ready_count += s_chunk;
                s_gathered = 0;
            }
        }
    }
    if (s_aec) {
        memcpy(frame, s_ready, MIC_FRAME_BYTES);
        s_ready_count -= MIC_FRAME_SAMPLES;
        memmove(s_ready, s_ready + MIC_FRAME_SAMPLES, (size_t)s_ready_count * sizeof(int16_t));
    }
    for (int i = 0; i < MIC_FRAME_SAMPLES; i++) {
        left += (float)frame[i] * frame[i];
    }
    heard_echo(heard, left, played, loudest_heard, loudest_played);
    // A microphone hears its own noise at the least: exact quiet is an ES7210 that lost its
    // settings (a dip in its power), or a TDM that lost its place.
    s_quiet = quiet ? s_quiet + 1 : 0;
    if (s_quiet >= QUIET_FRAMES) {
        open_again("the microphone has heard nothing at all for 2 s");
    }
}

// What the speaker plays, at the board's rate, given to the DMA in 32-bit slots, the sample
// in the top half of each, both of them: the ES8311 takes the left.
static void write_out(const int16_t *pcm, size_t samples) {
    s_played += samples;
    while (samples) {
        size_t n = samples < WRITE_SAMPLES ? samples : WRITE_SAMPLES;
        for (size_t i = 0; i < n; i++) {
            s_slots[2 * i] = s_slots[2 * i + 1] = (int32_t)((uint32_t)(uint16_t)pcm[i] << 16);
        }
        size_t written = 0;
        esp_err_t err = ESP_ERR_INVALID_STATE;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        if (s_open) {
            // Waits while the DMA is full: the speaker's pace, 90 ms ahead of it at most.
            err = i2s_channel_write(s_tx, s_slots, n * 2 * sizeof(int32_t), &written,
                                    READ_WAIT_MS);
        }
        xSemaphoreGive(s_lock);
        int64_t now = now_us();
        if (s_played_at < now) {
            s_played_at = now;  // it had fallen quiet
        }
        s_played_at += (int64_t)n * 1000000 / RATE;
        if (err != ESP_OK && !s_failed) {
            ESP_LOGW(TAG, "the speaker is not playing (%s): what it is given is lost",
                     esp_err_to_name(err));
            s_failed = true;
        }
        if (err != ESP_OK) {
            // At the pace it would have played, as audio.c counts on.
            int64_t wait_ms = (s_played_at - now) / 1000;
            if (wait_ms > 0) {
                vTaskDelay(pdMS_TO_TICKS(wait_ms));
            }
        }
        pcm += n;
        samples -= n;
    }
}

// Resample and write, in pieces whose output has room in s_resampled.
static void resample_out(const int16_t *pcm, size_t samples) {
    size_t most = (sizeof(s_resampled) / sizeof(s_resampled[0]) - 2) * (size_t)s_from / RATE;
    most = most ? most : 1;
    while (samples) {
        size_t n = samples < most ? samples : most;
        write_out(s_resampled, resample_run(&s_resample, pcm, n, s_resampled));
        pcm += n;
        samples -= n;
    }
}

void sound_play(const int16_t *pcm, size_t samples, int rate) {
    if (rate != s_from) {
        if (!resample_start(&s_resample, rate, RATE)) {
            ESP_LOGW(TAG, "cannot play audio at %d Hz", rate);  // audio_can_play's are taken
            return;
        }
        s_from = rate;
    }
    resample_out(pcm, samples);
}

void sound_played_out(void) {
    if (s_from) {
        // The last of it, still in the resampler's filter: played out with quiet after it,
        // and the next sound starts it afresh.
        static const int16_t quiet[RESAMPLE_MOST_HALF];
        resample_out(quiet, (size_t)s_resample.half);
        s_from = 0;
    }
    // What is still in the DMA, and one buffer more for where in it the speaker is.
    int64_t wait_ms = (s_played_at - now_us()) / 1000 + 1000 * DMA_FRAMES / RATE;
    if (wait_ms > 0) {
        vTaskDelay(pdMS_TO_TICKS(wait_ms));
    }
    if (s_played) {
        ESP_LOGI(TAG, "the speaker played %.2f s", (double)s_played / RATE);
    }
    s_played = 0;
    s_failed = false;
}

bool sound_cancels_echo(void) {
    return s_aec && s_open;
}
