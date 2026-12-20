// What the wake word hears in sound: microWakeWord's features of each 10 ms, as the Mac's
// bindle makes them (pymicro_features). In C, apart from wake_word.cc, so that
// tests/test_firmware.py can build it on the Mac and hold it against the Mac's.
#pragma once

#include <stdbool.h>

#include "frontend.h"

#ifdef __cplusplus
extern "C" {
#endif

// The front end's channels: the features of each step.
#define FEATURES_PER_STEP 40

// Sets `state` up for sound at `rate`, with a step of `step_ms`; false if out of memory.
bool features_start(struct FrontendState *state, int rate, int step_ms);

#ifdef __cplusplus
}
#endif
