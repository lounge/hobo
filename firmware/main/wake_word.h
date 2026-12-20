// The wake word, as bindle.c listens for it: microWakeWord's "hey hobo" once the board's
// microphone is read, and until then the stand-in in stand_in.c.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "sound.h"

// Whether the wake word ends in `frame`, the microphone's latest.
bool wake_word_heard(const int16_t frame[MIC_FRAME_SAMPLES]);
// Forget what has been heard: the wake word that began a command must not be heard again
// once the command is over.
void wake_word_reset(void);
