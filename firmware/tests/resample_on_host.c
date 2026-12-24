// The firmware's resampler (main/resample.c), built for this machine by
// test_firmware_resample.py to measure what it makes: 16-bit PCM in on stdin at FROM Hz, out
// on stdout at TO, given to it CHUNK samples at a time as the speaker's steps are.
#include <stdio.h>
#include <stdlib.h>

#include "resample.h"

int main(int argc, char **argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: resample_on_host FROM TO CHUNK\n");
        return 2;
    }
    static resample_t r;
    if (!resample_start(&r, atoi(argv[1]), atoi(argv[2]))) {
        fprintf(stderr, "cannot resample from %s to %s\n", argv[1], argv[2]);
        return 1;
    }
    size_t chunk = (size_t)atoi(argv[3]);
    int16_t *in = malloc(chunk * sizeof(*in));
    int16_t *out = malloc(resample_most(&r, chunk) * sizeof(*out));
    size_t got;
    while ((got = fread(in, sizeof(*in), chunk, stdin)) > 0) {
        size_t made = resample_run(&r, in, got, out);
        if (made > resample_most(&r, got)) {
            fprintf(stderr, "made %zu, more than the %zu said\n", made, resample_most(&r, got));
            return 1;
        }
        fwrite(out, sizeof(*out), made, stdout);
    }
    return 0;
}
