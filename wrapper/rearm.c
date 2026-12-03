/* SPDX-License-Identifier: GPL-3.0-or-later */
#define _POSIX_C_SOURCE 200809L /* pread, pwrite, fdatasync under -std=c11 */
#include "rearm.h"

#include <fcntl.h>
#include <string.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/ioctl.h>
#include <linux/fs.h>
#endif

/* Flush the write to the device, then drop the cached copy so the readback
 * comes from storage rather than from memory. The cache drops are best
 * effort: they fail harmlessly on a regular file (host tests). */
static int sync_fd(int fd)
{
#if defined(__linux__)
    if (fdatasync(fd) != 0)
        return -1;
    (void)ioctl(fd, BLKFLSBUF, 0);
    (void)posix_fadvise(fd, 0, 4096, POSIX_FADV_DONTNEED);
    return 0;
#else
    return fsync(fd);
#endif
}

enum rearm_result rearm_selector(int fd, const char **error)
{
    uint8_t before = 0xff, after = 0xff;
    const uint8_t armed = SELECTOR_RECOVERY;

    *error = "";
    if (pread(fd, &before, 1, SELECTOR_OFFSET) != 1) {
        *error = "read-before";
        return REARM_ERROR;
    }
    if (before == SELECTOR_RECOVERY)
        return REARM_ALREADY;
    if (before != SELECTOR_NORMAL) {
        *error = "unexpected-value";
        return REARM_UNEXPECTED;
    }
    if (pwrite(fd, &armed, 1, SELECTOR_OFFSET) != 1) {
        *error = "write";
        return REARM_ERROR;
    }
    if (sync_fd(fd) != 0) {
        *error = "sync";
        return REARM_ERROR;
    }
    if (pread(fd, &after, 1, SELECTOR_OFFSET) != 1) {
        *error = "read-after";
        return REARM_ERROR;
    }
    if (after != SELECTOR_RECOVERY) {
        *error = "readback-mismatch";
        return REARM_ERROR;
    }
    return REARM_ARMED;
}

int is_param_partition(const char *uevent, uint64_t sectors,
                       uint64_t expected_sectors)
{
    static const char key[] = "PARTNAME=";
    const char *line = uevent;

    if (sectors != expected_sectors)
        return 0;
    while (line && *line) {
        const char *eol = strchr(line, '\n');
        size_t len = eol ? (size_t)(eol - line) : strlen(line);
        if (len > sizeof(key) - 1 && strncmp(line, key, sizeof(key) - 1) == 0)
            return len == sizeof(key) - 1 + 5 &&
                   strncmp(line + sizeof(key) - 1, "param", 5) == 0;
        line = eol ? eol + 1 : NULL;
    }
    return 0;
}

enum launch decide_launch(int argc, const char *const *argv, long pid)
{
    /* The kernel may start PID 1 with arguments (for example "bootconfig"),
     * so the decision rests on the PID, never on argc. */
    if (pid == 1)
        return LAUNCH_WORKER_THEN_EXEC;
    if (argc == 3 && argv && argv[1] && argv[2] &&
        strcmp(argv[1], "--selftest") == 0)
        return LAUNCH_SELFTEST;
    return LAUNCH_EXEC_ONLY;
}

const char *rearm_name(enum rearm_result result)
{
    switch (result) {
    case REARM_ARMED: return "armed-00-to-02";
    case REARM_ALREADY: return "already-02";
    case REARM_UNEXPECTED: return "unexpected-left-alone";
    default: return "error";
    }
}
