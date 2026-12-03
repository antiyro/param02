/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * A static /init placed in the boot ramdisk in front of the stock init (which
 * is renamed /init.real). As PID 1 it forks a short-lived worker and execs
 * /init.real at once, with argv and envp untouched. The worker waits for the
 * param partition to appear, sets byte 0 to 02 if it is 00, and exits.
 *
 * Invariants:
 *  - PID 1 always reaches /init.real, whatever happens to the worker (fork
 *    failure, crash, partition not found): fail-open.
 *  - It never reboots and never blocks the boot path.
 *  - The worker mounts nothing: a mount left behind would make the stock
 *    init's switch-root fail. It reads the sysfs the stock init mounts at
 *    /sys through a directory fd, which stays valid after init moves it.
 *  - It only ever writes byte 0 of a block device whose PARTNAME is "param"
 *    and whose size is exactly PARAM_BYTES, and only from 00 to 02.
 */
#define _GNU_SOURCE
#include "rearm.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/sysmacros.h>
#endif

#ifndef REAL_INIT
#define REAL_INIT "/init.real"
#endif
#ifndef WORK_DIR
#define WORK_DIR "/.twrp-first"
#endif

#define DISCOVER_SECONDS 12.0    /* give up if param has not appeared */
#define DISCOVER_NS 2000000L     /* poll every 2 ms */
#define RECHECK_TRIES 60         /* x 100 ms = 6 s */
#define RECHECK_NS 100000000L
#define MAX_RECHECK_LOGS 4       /* /dev/kmsg rate-limits writers */

static int kmsg_fd = -1;

static double boot_seconds(void)
{
    struct timespec now = {0, 0};
#if defined(CLOCK_BOOTTIME)
    clock_gettime(CLOCK_BOOTTIME, &now);
#else
    clock_gettime(CLOCK_MONOTONIC, &now);
#endif
    return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

static void nap(long ns)
{
    struct timespec delay = {0, ns};
    nanosleep(&delay, NULL);
}

__attribute__((format(printf, 1, 2)))
static void klog(const char *fmt, ...)
{
    char body[200], record[230];
    va_list ap;
    int n;

    if (kmsg_fd < 0)
        return;
    va_start(ap, fmt);
    n = vsnprintf(body, sizeof(body), fmt, ap);
    va_end(ap);
    if (n <= 0)
        return;
    n = snprintf(record, sizeof(record), "<5>twrp-first: %s\n", body);
    if (n > 0)
        (void)!write(kmsg_fd, record, (size_t)n);
}

/* Opened in PID 1 before the fork, O_CLOEXEC so the stock init never
 * inherits it. /dev may not exist yet: fall back to a private node. */
static void open_kmsg(void)
{
    kmsg_fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
#if defined(__linux__)
    if (kmsg_fd < 0) {
        mkdir(WORK_DIR, 0700);
        unlink(WORK_DIR "/kmsg");
        if (mknod(WORK_DIR "/kmsg", S_IFCHR | 0600, makedev(1, 11)) == 0) {
            kmsg_fd = open(WORK_DIR "/kmsg", O_WRONLY | O_CLOEXEC);
            unlink(WORK_DIR "/kmsg");
        }
        rmdir(WORK_DIR);
    }
#endif
}

static int read_small(int dirfd, const char *path, char *buf, size_t cap)
{
    size_t len = 0;
    ssize_t n;
    int fd = openat(dirfd, path, O_RDONLY | O_CLOEXEC);

    if (fd < 0)
        return -1;
    while (len + 1 < cap && (n = read(fd, buf + len, cap - 1 - len)) > 0)
        len += (size_t)n;
    close(fd);
    buf[len] = '\0';
    return (int)len;
}

/* Scans class/block (through block_fd) for PARTNAME=param of the right size. */
static int find_param(int block_fd, unsigned *major, unsigned *minor)
{
    char path[300], uevent[1024], size[64], dev[64];
    struct dirent *entry;
    int found = 0, scan_fd = dup(block_fd);
    DIR *dir;

    if (scan_fd < 0)
        return 0;
    dir = fdopendir(scan_fd);
    if (!dir) {
        close(scan_fd);
        return 0;
    }
    rewinddir(dir);
    while (!found && (entry = readdir(dir)) != NULL) {
        char *colon;
        if (entry->d_name[0] == '.')
            continue;
        snprintf(path, sizeof(path), "%s/uevent", entry->d_name);
        if (read_small(block_fd, path, uevent, sizeof(uevent)) < 0 ||
            !strstr(uevent, "PARTNAME=param"))
            continue;
        snprintf(path, sizeof(path), "%s/size", entry->d_name);
        if (read_small(block_fd, path, size, sizeof(size)) < 0)
            continue;
        if (!is_param_partition(uevent, strtoull(size, NULL, 10), PARAM_SECTORS))
            continue;
        snprintf(path, sizeof(path), "%s/dev", entry->d_name);
        if (read_small(block_fd, path, dev, sizeof(dev)) < 0 ||
            (colon = strchr(dev, ':')) == NULL)
            continue;
        *major = (unsigned)strtoul(dev, NULL, 10);
        *minor = (unsigned)strtoul(colon + 1, NULL, 10);
        found = 1;
    }
    closedir(dir); /* closes scan_fd only */
    return found;
}

static int last_errno;

/* Private node: create, open, unlink, then confirm it is the same block
 * device, of the expected size. */
static int open_param(unsigned major, unsigned minor)
{
#if defined(__linux__)
    struct stat st;
    off_t end;
    int fd;

    mkdir(WORK_DIR, 0700);
    unlink(WORK_DIR "/param");
    if (mknod(WORK_DIR "/param", S_IFBLK | 0600, makedev(major, minor)) != 0) {
        last_errno = errno;
        return -1;
    }
    fd = open(WORK_DIR "/param", O_RDWR | O_CLOEXEC);
    last_errno = errno;
    unlink(WORK_DIR "/param");
    if (fd < 0)
        return -1;
    end = lseek(fd, 0, SEEK_END);
    if (fstat(fd, &st) != 0 || !S_ISBLK(st.st_mode) ||
        st.st_rdev != makedev(major, minor) || end < 0 ||
        (uint64_t)end != PARAM_BYTES) {
        last_errno = 0;
        close(fd);
        return -1;
    }
    return fd;
#else
    (void)major;
    (void)minor;
    errno = ENOSYS;
    return -1;
#endif
}

__attribute__((noreturn))
static void worker(void)
{
    const char *error = "";
    unsigned major = 0, minor = 0;
    int block_fd = -1, fd = -1, tries, found00 = 0, tick, seen_sysfs = 0;
    int read_errors = 0, rearm_errors = 0, first_errno = 0;
    uint8_t first = 0xff;
    enum rearm_result result;
    double deadline;

#if defined(TWRP_FIRST_TEST_CRASH_WORKER)
    abort(); /* test build only: proves the boot goes on without the worker */
#endif
    mlockall(MCL_CURRENT | MCL_FUTURE);
    setsid();
    /* fds 0-2 are left as inherited. PID 1 may start without a console, and
     * then the kmsg fd is one of them: closing them would silence the log. */
    deadline = boot_seconds() + DISCOVER_SECONDS;

    for (tries = 0; boot_seconds() < deadline; tries++) {
        if (block_fd < 0) {
            /* Only the /sys the stock init mounts first: a worker that
             * starts after init moved it is too late and must not write. */
            block_fd = open("/sys/class/block", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
            if (block_fd >= 0)
                seen_sysfs = 1;
            if (block_fd < 0 &&
                (access("/first_stage_ramdisk/sys/class/block", F_OK) == 0 ||
                 access("/system/sys/class/block", F_OK) == 0)) {
                klog("sysfs already moved, no write");
                rmdir(WORK_DIR);
                _exit(0);
            }
        }
        if (block_fd >= 0 && find_param(block_fd, &major, &minor)) {
            fd = open_param(major, minor);
            if (fd >= 0)
                break;
        }
        nap(DISCOVER_NS);
    }
    if (block_fd >= 0)
        close(block_fd);
    rmdir(WORK_DIR);
    if (fd < 0) {
        if (!seen_sysfs)
            klog("sysfs never seen in %.0f s (too late or not mounted), no write",
                 DISCOVER_SECONDS);
        else if (last_errno)
            klog("param found but not opened (errno %d), no write", last_errno);
        else
            klog("param not found after %.0f s (%d tries), no write",
                 DISCOVER_SECONDS, tries);
        _exit(0);
    }

    if (pread(fd, &first, 1, SELECTOR_OFFSET) != 1)
        first_errno = errno;
    result = rearm_selector(fd, &error);
    if (first_errno)
        klog("t=%.3f selector unreadable (errno %d) -> %s%s%s", boot_seconds(),
             first_errno, rearm_name(result), *error ? " " : "", error);
    else
        klog("t=%.3f selector was %02x -> %s%s%s", boot_seconds(), first,
             rearm_name(result), *error ? " " : "", error);

    /* Something may write 00 shortly after: re-arm for a few seconds. */
    for (tick = 0; tick < RECHECK_TRIES; tick++) {
        uint8_t now = 0xff;
        nap(RECHECK_NS);
#if defined(__linux__)
        /* read storage, not a cached copy */
        (void)posix_fadvise(fd, 0, 4096, POSIX_FADV_DONTNEED);
#endif
        if (pread(fd, &now, 1, SELECTOR_OFFSET) != 1) {
            if (!read_errors++)
                first_errno = errno;
            continue;
        }
        if (now != SELECTOR_NORMAL)
            continue;
        found00++;
        result = rearm_selector(fd, &error);
        if (result == REARM_ERROR)
            rearm_errors++;
        if (found00 <= MAX_RECHECK_LOGS)
            klog("t=%.3f found 00 again -> %s%s%s", boot_seconds(),
                 rearm_name(result), *error ? " " : "", error);
    }
    klog("done, found 00 again %d times, re-arm errors %d, read errors %d (errno %d)",
         found00, rearm_errors, read_errors, read_errors ? first_errno : 0);
    close(fd);
    _exit(0);
}

static int selftest(const char *path)
{
    const char *error = "";
    enum rearm_result result;
    int fd = open(path, O_RDWR | O_CLOEXEC);

    if (fd < 0) {
        printf("selftest: cannot open %s\n", path);
        return 1;
    }
    result = rearm_selector(fd, &error);
    close(fd);
    printf("selftest: %s%s%s\n", rearm_name(result), *error ? " " : "", error);
    return result == REARM_ERROR ? 1 : 0;
}

int main(int argc, char **argv, char **envp)
{
    static char fallback_name[] = "/init";
    char *fallback[] = {fallback_name, NULL};
    char **av = (argv && argv[0]) ? argv : fallback;

    switch (decide_launch(argc, (const char *const *)av, (long)getpid())) {
    case LAUNCH_SELFTEST:
        return selftest(av[2]);
    case LAUNCH_WORKER_THEN_EXEC:
        open_kmsg();
        if (fork() == 0)
            worker();
        break; /* parent, or fork failure: straight to the stock init */
    case LAUNCH_EXEC_ONLY:
        break;
    }
    execve(REAL_INIT, av, envp);
    /* Nothing safe is left. Never reboot: PID 1 exiting panics the kernel,
     * the same outcome as a missing init. */
    _exit(127);
}
