// Audio at one rate made into another, a piece at a time: what the speaker is given (Hobo's
// voice, the chime and the ring, at 24 kHz) made into the rate the board's sound runs at,
// which echo cancelling holds to the microphone's 16 kHz (sound.c). In plain C, so that
// tests/test_firmware_resample.py builds it for this machine and measures what it does.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define RESAMPLE_MOST_RATE 48000  // audio.c's MOST_RATE: the most it is given
#define RESAMPLE_LEAST_RATE 16000  // the least it makes, which sets how long its filter is
// Zero crossings of the filter on each side: the more, the sharper it cuts, and the more
// inputs each output is made from. At 8, what lies just above 8 kHz in Hobo's voice came
// back below it, only 20 dB down.
#define RESAMPLE_ZEROS 16
// Where the filter cuts, as a share of the lower of the two rates' Nyquist frequencies: half
// way down there (24 kHz into 16 kHz: at 7.2 kHz, of the 8 that 16 kHz could hold), so that
// what lies above the lower rate's reach is gone before it, and not folded back below it.
#define RESAMPLE_CUTS_PERCENT 90
// The most inputs an output is made from, on each side: from 48 kHz into 16 kHz, 54.
#define RESAMPLE_MOST_HALF                                                                    \
    (RESAMPLE_ZEROS * RESAMPLE_MOST_RATE * 100 / (RESAMPLE_LEAST_RATE * RESAMPLE_CUTS_PERCENT) \
     + 1)
// An output falls between two inputs at one of `to / gcd(from, to)` moments: so few for the
// rates that come (24 kHz into 16: 2, at an input or half way to the next) that the filter
// is worked out for each once. More (44.1 kHz into 16: 160) and it is worked out each time.
#define RESAMPLE_MOST_PHASES 4

typedef struct {
    int from, to;  // the rates; equal, it copies
    float scale;   // the filter's cutoff, as a share of the input's Nyquist frequency
    int half;      // the inputs each side of an output that it is made from
    int apart;     // gcd(from, to): every moment an output falls at is a whole number of these
    // When the next output is due, after the input at the middle of the line, in 1/to of
    // an input: whole numbers, so that a long reply does not drift from what was sent.
    int64_t due;
    // The last 2 * half inputs, twice over, so that line[at] to line[at + 2 * half - 1]
    // are all of them in order, oldest first, without wrapping round.
    float line[4 * RESAMPLE_MOST_HALF];
    int at;
    int phases;  // 0 when there are more than RESAMPLE_MOST_PHASES
    float taps[RESAMPLE_MOST_PHASES][2 * RESAMPLE_MOST_HALF];  // the filter at each
} resample_t;

// Start afresh, from audio at `from` Hz into audio at `to`, as if quiet came before it:
// false for rates it cannot take (see above), with which nothing is to be played.
bool resample_start(resample_t *r, int from, int to);
// The most that `samples` more can make: room for resample_run's output.
size_t resample_most(const resample_t *r, size_t samples);
// Take `samples` more and write what they make to `out`, which has room for resample_most
// of them, and return how many that was. Each piece goes on from where the last left off;
// what comes out lags what went in by `half` inputs, the filter's own delay (1.1 ms from
// 24 kHz).
size_t resample_run(resample_t *r, const int16_t *in, size_t samples, int16_t *out);
