// Band-limited interpolation: each output is made from the inputs around the moment it falls
// at, weighed by a windowed sinc, stretched when the rate falls so that it passes nothing
// the slower rate cannot hold (which would come back as a whistle below it). The filter is
// worked out once, from its middle out, and read between its steps along a straight line,
// for any two rates; for the few moments an output falls at from the rates that come, its
// taps are worked out once more, at the start.

#include "resample.h"

#include <math.h>
#include <string.h>

#define STEPS 64  // the table's steps per zero crossing: read between them, 70 dB clean
#define BETA 8.0  // Kaiser's window: 80 dB down beyond what the filter passes
#define PI 3.14159265358979323846

static float s_filter[RESAMPLE_ZEROS * STEPS + 2];  // the last two 0: its end, and past it
static bool s_made;

// The modified Bessel function of the first kind, order 0, that Kaiser's window is made of.
static double bessel_i0(double x) {
    double sum = 1, term = 1;
    for (int k = 1; k < 64 && term > sum * 1e-12; k++) {
        term *= (x / (2 * k)) * (x / (2 * k));
        sum += term;
    }
    return sum;
}

static void make_filter(void) {
    for (int i = 0; i < RESAMPLE_ZEROS * STEPS; i++) {
        double u = (double)i / STEPS;  // zero crossings from the middle
        double sinc = i ? sin(PI * u) / (PI * u) : 1;
        double w = u / RESAMPLE_ZEROS;
        s_filter[i] = (float)(sinc * bessel_i0(BETA * sqrt(1 - w * w)) / bessel_i0(BETA));
    }
    s_filter[RESAMPLE_ZEROS * STEPS] = 0;
    s_filter[RESAMPLE_ZEROS * STEPS + 1] = 0;
    s_made = true;
}

// The filter `u` zero crossings from its middle.
static float filter_at(float u) {
    float at = u * STEPS;
    if (at >= RESAMPLE_ZEROS * STEPS) {
        return 0;
    }
    int i = (int)at;
    return s_filter[i] + (at - (float)i) * (s_filter[i + 1] - s_filter[i]);
}

// The weight of each input in the line, for an output `f` of an input after its middle:
// the half before it and the half after, scaled so that a steady sound keeps its level.
static void weigh(const resample_t *r, float f, float *taps) {
    for (int k = 0; k < 2 * r->half; k++) {
        taps[k] = filter_at(fabsf((float)(k - r->half + 1) - f) * r->scale) * r->scale;
    }
}

static int16_t made_at(const resample_t *r, int64_t due) {
    const float *x = &r->line[r->at];
    float sum = 0;
    if (r->phases) {
        const float *taps = r->taps[due / r->apart];
        for (int k = 0; k < 2 * r->half; k++) {
            sum += x[k] * taps[k];
        }
    } else {
        float f = (float)due / (float)r->to;
        for (int k = 0; k < 2 * r->half; k++) {
            sum += x[k] * filter_at(fabsf((float)(k - r->half + 1) - f) * r->scale) * r->scale;
        }
    }
    long out = lrintf(sum);
    return (int16_t)(out > INT16_MAX ? INT16_MAX : out < INT16_MIN ? INT16_MIN : out);
}

static int gcd(int a, int b) {
    while (b) {
        int rest = a % b;
        a = b;
        b = rest;
    }
    return a;
}

bool resample_start(resample_t *r, int from, int to) {
    if (from <= 0 || from > RESAMPLE_MOST_RATE || to < RESAMPLE_LEAST_RATE) {
        return false;
    }
    if (!s_made) {
        make_filter();
    }
    memset(r, 0, sizeof(*r));  // the line quiet
    r->from = from;
    r->to = to;
    r->scale = (from < to ? 1.0f : (float)to / (float)from) * RESAMPLE_CUTS_PERCENT / 100;
    r->half = (int)ceilf(RESAMPLE_ZEROS / r->scale);
    if (r->half > RESAMPLE_MOST_HALF) {
        return false;
    }
    r->apart = gcd(from, to);
    if (to / r->apart <= RESAMPLE_MOST_PHASES) {
        r->phases = to / r->apart;
        for (int p = 0; p < r->phases; p++) {
            weigh(r, (float)p / (float)r->phases, r->taps[p]);
        }
    }
    // The first output at the first input, which is in the middle of the line once `half`
    // more have come after it.
    r->due = (int64_t)(r->half + 1) * to;
    return true;
}

size_t resample_most(const resample_t *r, size_t samples) {
    if (r->from == r->to) {
        return samples;
    }
    // Each input brings `due` closer by `to`, each output puts it off by `from`, and it is
    // left at least `to` and less than `to + from` after each: one more at most than the
    // inputs' length.
    return (samples * (size_t)r->to + (size_t)r->from - 1) / (size_t)r->from + 1;
}

size_t resample_run(resample_t *r, const int16_t *in, size_t samples, int16_t *out) {
    if (r->from == r->to) {
        memmove(out, in, samples * sizeof(*in));
        return samples;
    }
    int width = 2 * r->half;
    size_t made = 0;
    for (size_t i = 0; i < samples; i++) {
        r->line[r->at] = r->line[r->at + width] = in[i];
        r->at = r->at + 1 == width ? 0 : r->at + 1;
        r->due -= r->to;
        while (r->due < r->to) {
            out[made++] = made_at(r, r->due);
            r->due += r->from;
        }
    }
    return made;
}
