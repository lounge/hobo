// The board's microphone and speaker, as audio.c drives them: the board's own (sound.c: the
// ES7210 and the ES8311), or stand-ins for both (stand_in.c), which QEMU runs with. Which,
// is "The microphone and speaker" under "Hobo's bindle" in menuconfig.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "settings.h"

#define MIC_RATE 16000
#define MIC_FRAME_SAMPLES 1280  // 80 ms: protocol.MIC_FRAME_SAMPLES, the wake word's step
// A frame, and the most the bindle sends at a time (link.c).
#define MIC_FRAME_BYTES (MIC_FRAME_SAMPLES * sizeof(int16_t))

// Get the microphone and the speaker going, at the gains and volume `s` gives them. At
// startup, before the others.
void sound_start(const settings_t *s);
// The microphone's next frame: waits until it has been heard, up to 80 ms.
void sound_listen(int16_t frame[MIC_FRAME_SAMPLES]);
// Play `samples` at `rate`, returning about as they are played, so that a pause or a stop
// takes hold between two calls.
void sound_play(const int16_t *pcm, size_t samples, int rate);
// Wait until the speaker has played all it was given: called when there is nothing more.
void sound_played_out(void);
// What the microphone hears has none of the speaker's sound in it, so it is worth sending
// to Hobo while a reply plays: a "stop" said over it is heard.
bool sound_cancels_echo(void);
