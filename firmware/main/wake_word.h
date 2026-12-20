// The wake word, as bindle.c listens for it: microWakeWord's "hey hobo", the model the Mac's
// bindle wakes with as hey_hobo.tflite, run as it runs it (wake_word.cc).
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "sound.h"

#ifdef __cplusplus
extern "C" {
#endif

// Loads the model, once, before the first frame. Stops the board if it cannot: a bindle
// without its wake word is no use.
void wake_word_start(void);
// Whether the wake word ends in `frame`, the microphone's latest.
bool wake_word_heard(const int16_t frame[MIC_FRAME_SAMPLES]);
// Forget what has been heard: the wake word that began a command must not be heard again
// once the command is over.
void wake_word_reset(void);
// The model's file name, as Hobo is told it in hello for its dashboard.
const char *wake_word_name(void);

#ifdef __cplusplus
}
#endif
