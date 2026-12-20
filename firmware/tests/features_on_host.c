// The firmware's features (main/features.c), built for this machine by test_firmware.py to
// hold against the Mac's: 16 kHz 16-bit PCM from the file named, and the features of each
// step out, as the front end gives them.
#include <stdio.h>
#include <stdlib.h>

#include "features.h"

int main(int argc, char **argv) {
    static int16_t pcm[16000 * 60];
    FILE *in = argc == 3 ? fopen(argv[1], "rb") : NULL;
    if (!in) {
        fprintf(stderr, "usage: features_on_host PCM STEP_MS\n");
        return 2;
    }
    size_t samples = fread(pcm, sizeof(pcm[0]), sizeof(pcm) / sizeof(pcm[0]), in);
    struct FrontendState state;
    if (!features_start(&state, 16000, atoi(argv[2]))) {
        return 1;
    }
    for (size_t at = 0; at < samples;) {
        size_t read = 0;
        struct FrontendOutput out = FrontendProcessSamples(&state, pcm + at, samples - at,
                                                           &read);
        at += read;
        fwrite(out.values, sizeof(out.values[0]), out.size, stdout);
    }
    return 0;
}
