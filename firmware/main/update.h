// The firmware brought up to date over the network, from Hobo: `update` in packages/protocol,
// whose module docstring is the spec. The board's flash has two app partitions (partitions.csv):
// an update is written into the one not running, and the board starts it on trial, keeping it
// once Hobo has let it in. One that does not get that far, as it stops for good, restarts or
// takes too long, is given up for the one before it, which the bootloader starts again
// (CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE).
#pragma once

#include "settings.h"

// At startup, before the hello: what runs, and whether on trial.
void update_start(void);
// What the hello says it runs: the SHA-256 of the firmware's ELF, in hex, as Hobo reads it
// from a build, and the machine it was built for (CONFIG_BINDLE_MACHINE).
const char *update_firmware(void);
const char *update_machine(void);
// Hobo has let it in: a firmware on trial is kept.
void update_kept(void);
// It cannot go on, for what a person must put right: a firmware on trial is given up, and
// the board starts the one before it. Returns if it is not on trial, or cannot go back.
void update_failed(void);
// Fetch the firmware at `path` on Hobo's address, over HTTPS checked as the link is, and
// start it. Never returns: the board starts again, with the new firmware or, if it could not
// be had, the one it has. Once the link is stopped, as TLS needs the memory it held, in the
// bindle's task, whose stack is sized for TLS (main.c).
void update_run(const settings_t *s, const char *path);
