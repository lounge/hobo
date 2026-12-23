// The wake word: microWakeWord's "hey hobo" (packages/bindle/src/bindle/hey_hobo.tflite and
// the manifest beside it, which main/CMakeLists.txt reads), run as the Mac's bindle runs it
// through pymicro_wakeword (bindle/wakeword.py): the same features of each 10 ms
// (features.c); the model given them a few at a time; and the average of its last answers
// held against the manifest's cutoff.
// C++ only because TensorFlow Lite Micro is: the rest of the firmware sees wake_word.h.

#include "wake_word.h"

#include <cmath>
#include <new>

#include "esp_err.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "features.h"
#include "tensorflow/lite/micro/micro_allocator.h"
#include "tensorflow/lite/micro/micro_interpreter.h"
#include "tensorflow/lite/micro/micro_mutable_op_resolver.h"
#include "tensorflow/lite/micro/micro_resource_variable.h"
#include "tensorflow/lite/micro/schema/schema_generated.h"

static const char *TAG = "wake_word";

#define STEP_SAMPLES (MIC_RATE * WAKE_WORD_STEP_MS / 1000)
// Room for the model's streaming state, which it keeps in resource variables: what it
// heard of the slices before.
#define VARIABLES_ARENA 2048
#define MOST_VARIABLES 32

static_assert(MIC_FRAME_SAMPLES % STEP_SAMPLES == 0, "a frame is whole steps of features");

extern const uint8_t s_model[] asm("_binary_wake_word_model_start");

// The operations microWakeWord's streaming models are made of. One trained afresh with
// another fails to load, and the board says which is missing.
static tflite::MicroMutableOpResolver<13> s_ops;
alignas(16) static uint8_t s_arena[WAKE_WORD_ARENA];
alignas(16) static uint8_t s_variables[VARIABLES_ARENA];
alignas(tflite::MicroInterpreter) static uint8_t s_room[sizeof(tflite::MicroInterpreter)];
static tflite::MicroAllocator *s_allocator;      // of s_variables
static tflite::MicroInterpreter *s_interpreter;  // NULL: deaf, if a reset failed
static TfLiteTensor *s_input;
static TfLiteTensor *s_output;
static int s_stride;                    // slices the model takes at once
static double s_input_scale;
static int s_input_zero_point;
static double s_output_scale;
static int s_output_zero_point;
static int s_sliced;                    // slices in the input so far
static uint8_t s_answers[WAKE_WORD_WINDOW];
static int s_next;                      // where the next answer goes
static int s_answered;                  // answers since the model was loaded, up to the window
static struct FrontendState s_front;
static int64_t s_busy_us;               // time spent listening for it, for the log
static uint32_t s_frames;

// The model as first loaded: what the Mac's bindle does after each wake too, so that what it
// heard before is gone. TensorFlow Lite Micro's own Reset() would not run again what the
// model's CALL_ONCE sets up. Whether it could be run, saying why not.
static bool load(void) {
    if (s_interpreter) {
        s_interpreter->~MicroInterpreter();
        s_interpreter = nullptr;
    }
    s_sliced = s_next = s_answered = 0;
    s_allocator = tflite::MicroAllocator::Create(s_variables, sizeof(s_variables));
    tflite::MicroResourceVariables *resources =
        s_allocator ? tflite::MicroResourceVariables::Create(s_allocator, MOST_VARIABLES) : nullptr;
    if (!resources) {
        ESP_LOGE(TAG, "no room for the model's state: raise VARIABLES_ARENA");
        return false;
    }
    auto *interpreter = new (s_room) tflite::MicroInterpreter(
        tflite::GetModel(s_model), s_ops, s_arena, sizeof(s_arena), resources);
    if (interpreter->AllocateTensors() != kTfLiteOk) {
        ESP_LOGE(TAG, "%s cannot be run, as its log says above", WAKE_WORD_MODEL);
        interpreter->~MicroInterpreter();
        return false;
    }
    s_input = interpreter->input(0);
    s_output = interpreter->output(0);
    if (s_input->type != kTfLiteInt8 || s_input->dims->size != 3
        || s_input->dims->data[2] != FEATURES_PER_STEP || s_input->dims->data[1] < 1
        || s_output->type != kTfLiteUInt8) {
        ESP_LOGE(TAG, "%s is not a microWakeWord model: it takes no slices of %d features",
                 WAKE_WORD_MODEL, FEATURES_PER_STEP);
        interpreter->~MicroInterpreter();
        return false;
    }
    s_stride = s_input->dims->data[1];
    s_input_scale = s_input->params.scale;
    s_input_zero_point = s_input->params.zero_point;
    s_output_scale = s_output->params.scale;
    s_output_zero_point = s_output->params.zero_point;
    s_interpreter = interpreter;
    return true;
}

// A feature from the front end as the model takes it. pymicro_features gives the Mac the
// front end's value over 25.6, the scale microWakeWord trained on, and pymicro_wakeword
// rounds it to the input's scale half to even (numpy's round), as rint does here. Clamped
// where the Mac's would wrap round: a feature louder than any the model was trained on.
static int8_t quantize(uint16_t value) {
    double q = std::rint(value * 0.0390625 / s_input_scale + s_input_zero_point);
    return (int8_t)(q < -128 ? -128 : q > 127 ? 127 : q);
}

// The average of the model's last answers once given another slice of features, as sure as
// it is that the wake word was said, from 0 to 1. 0 until it has answered as many times as
// it averages.
static double slice(const uint16_t *values) {
    int8_t *input = s_input->data.int8 + s_sliced * FEATURES_PER_STEP;
    for (int i = 0; i < FEATURES_PER_STEP; i++) {
        input[i] = quantize(values[i]);
    }
    if (++s_sliced < s_stride) {
        return 0;
    }
    s_sliced = 0;  // the next slices take their place: the model keeps what it needs of them
    if (s_interpreter->Invoke() != kTfLiteOk) {
        ESP_LOGE(TAG, "%s failed, as its log says above", WAKE_WORD_MODEL);
        return 0;
    }
    s_answers[s_next] = s_output->data.uint8[0];
    s_next = (s_next + 1) % WAKE_WORD_WINDOW;
    if (s_answered < WAKE_WORD_WINDOW) {
        s_answered++;
    }
    if (s_answered < WAKE_WORD_WINDOW) {
        return 0;
    }
    int sum = 0;
    for (int i = 0; i < WAKE_WORD_WINDOW; i++) {
        sum += s_answers[i] - s_output_zero_point;
    }
    return sum * s_output_scale / WAKE_WORD_WINDOW;
}

void wake_word_start(void) {
    if (!features_start(&s_front, MIC_RATE, WAKE_WORD_STEP_MS)) {
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }
    s_ops.AddAssignVariable();
    s_ops.AddCallOnce();
    s_ops.AddConcatenation();
    s_ops.AddConv2D();
    s_ops.AddDepthwiseConv2D();
    s_ops.AddFullyConnected();
    s_ops.AddLogistic();
    s_ops.AddQuantize();
    s_ops.AddReadVariable();
    s_ops.AddReshape();
    s_ops.AddSplitV();
    s_ops.AddStridedSlice();
    s_ops.AddVarHandle();
    if (!load()) {
        ESP_ERROR_CHECK(ESP_FAIL);
    }
    ESP_LOGI(TAG, "%s, %d slices at a time, its last %d answers above %.2f; %u of its %u "
             "bytes used, and %u of %u for its state", WAKE_WORD_MODEL, s_stride,
             WAKE_WORD_WINDOW, WAKE_WORD_CUTOFF, (unsigned)s_interpreter->arena_used_bytes(),
             (unsigned)sizeof(s_arena), (unsigned)s_allocator->used_bytes(),
             (unsigned)sizeof(s_variables));
}

bool wake_word_heard(const int16_t frame[MIC_FRAME_SAMPLES]) {
    if (!s_interpreter) {
        return false;
    }
    int64_t began = esp_timer_get_time();
    double sure = 0;
    for (size_t at = 0; at < MIC_FRAME_SAMPLES;) {
        size_t read = 0;
        struct FrontendOutput out =
            FrontendProcessSamples(&s_front, frame + at, STEP_SAMPLES, &read);
        if (!read) {
            break;
        }
        at += read;
        if (out.size == FEATURES_PER_STEP) {
            sure = std::fmax(sure, slice(out.values));
        }
    }
    s_busy_us += esp_timer_get_time() - began;
    s_frames++;
    if (sure < WAKE_WORD_CUTOFF) {
        return false;
    }
    // How long a frame takes, as the board's own speed is unknown until it runs there.
    ESP_LOGI(TAG, "heard, %.2f sure, in %.1f ms a frame", sure,
             (double)s_busy_us / 1000 / s_frames);
    return true;
}

void wake_word_reset(void) {
    // Not the front end: what it learnt of the room's quiet is still so.
    if (!load()) {
        ESP_LOGE(TAG, "no wake word until the board starts again");
    }
}

const char *wake_word_name(void) {
    return WAKE_WORD_MODEL;
}
