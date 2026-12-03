/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Pure logic of the boot wrapper, kept apart from main.c so the host tests can
 * exercise it without a device.
 */
#ifndef TWRP_FIRST_REARM_H
#define TWRP_FIRST_REARM_H

#include <stdint.h>

#define SELECTOR_OFFSET 0
#define SELECTOR_NORMAL 0x00
#define SELECTOR_RECOVERY 0x02

/* Size of the param partition, in 512-byte sectors. The build sets it per
 * device (see bin/known-devices.txt); the wrapper refuses any other size. */
#ifndef PARAM_SECTORS
#define PARAM_SECTORS 20480 /* 10 MiB */
#endif
#define PARAM_BYTES ((uint64_t)PARAM_SECTORS * 512u)

enum rearm_result {
    REARM_ARMED,          /* 00 -> 02, synced and read back */
    REARM_ALREADY,        /* was 02, nothing written */
    REARM_UNEXPECTED,     /* any other value, nothing written */
    REARM_ERROR,          /* I/O error or readback mismatch */
};

enum launch {
    LAUNCH_WORKER_THEN_EXEC, /* PID 1: fork the worker, exec the real init */
    LAUNCH_SELFTEST,         /* not PID 1, "--selftest FILE": arm FILE */
    LAUNCH_EXEC_ONLY,        /* anything else: exec the real init */
};

/* Reads byte 0 of fd; writes 02 only if it is 00. */
enum rearm_result rearm_selector(int fd, const char **error);

/* Returns 1 if uevent text has PARTNAME=param and sectors matches. */
int is_param_partition(const char *uevent, uint64_t sectors,
                       uint64_t expected_sectors);

enum launch decide_launch(int argc, const char *const *argv, long pid);

const char *rearm_name(enum rearm_result result);

#endif
