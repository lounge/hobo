// The microphone's frames and the speaker's queue, between the bindle (bindle.c) and the
// board's sound (sound.h): what bindle.client's `Audio` is to the Python bindle.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sound.h"

// Get the speaker going, and the sound, as `s` tunes it. At startup: it stops the board if
// there is no memory for the speaker's queue, or for its task and the microphone's.
void audio_start(const settings_t *s);
// Start hearing, telling `listener` of each frame with a task notification. Once Hobo is
// there: nothing heard before could be sent, and a recording played in place of the
// microphone must not be used up waiting for it.
void audio_listen(TaskHandle_t listener);
// The oldest frame heard and not yet taken, if there is one.
bool audio_heard(int16_t frame[MIC_FRAME_SAMPLES]);
// Whether audio at `rate` can be played: 25 Hz to 48 kHz.
bool audio_can_play(int rate);
// Queue audio for the speaker, 16-bit mono at `rate`, in whole samples; returns at once.
void audio_play(const void *pcm, size_t bytes, int rate);
// Something is queued, held or still sounding.
bool audio_playing(void);
// How much of what was queued is still to play, held or not, in µs.
int64_t audio_left_us(void);
// Fall silent at once, dropping what is queued.
void audio_stop(void);
// Fall silent, keeping what is queued and what is queued from now on.
void audio_pause(void);
// Play on after audio_pause, from where it stopped. Nothing if not paused.
void audio_resume(void);
