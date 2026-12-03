/* SPDX-License-Identifier: GPL-3.0-or-later
 * Host tests for wrapper/rearm.c. Build and run: tests/run-wrapper.sh */
#define _POSIX_C_SOURCE 200809L /* pread, pwrite, fdatasync under -std=c11 */
#include "../wrapper/rearm.h"

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int failures;
#define CHECK(cond, msg) do { if (!(cond)) { failures++; printf("FAIL: %s\n", msg); } } while (0)

static int file_with(const char *path, const unsigned char *bytes, size_t n)
{
    int fd = open(path, O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (fd < 0 || write(fd, bytes, n) != (ssize_t)n) { perror(path); exit(2); }
    return fd;
}

static unsigned char byte0(int fd)
{
    unsigned char b = 0xee;
    if (pread(fd, &b, 1, 0) != 1) return 0xee;
    return b;
}

int main(int argc, char **argv)
{
    const char *dir = argc > 1 ? argv[1] : "/tmp";
    char path[512];
    const char *err;
    int fd;

    snprintf(path, sizeof(path), "%s/rearm-test.bin", dir);

    { unsigned char b[4] = {0x00, 0x11, 0x22, 0x33};
      fd = file_with(path, b, 4);
      CHECK(rearm_selector(fd, &err) == REARM_ARMED, "00 arms");
      CHECK(byte0(fd) == 0x02, "00 becomes 02");
      { unsigned char rest[3]; (void)!pread(fd, rest, 3, 1);
        CHECK(memcmp(rest, b + 1, 3) == 0, "only byte 0 changes"); }
      CHECK(rearm_selector(fd, &err) == REARM_ALREADY, "02 left alone");
      close(fd); }

    { unsigned char b[2] = {0x07, 0x00};
      fd = file_with(path, b, 2);
      CHECK(rearm_selector(fd, &err) == REARM_UNEXPECTED, "unknown value refused");
      CHECK(byte0(fd) == 0x07, "unknown value not written");
      close(fd); }

    { fd = file_with(path, (const unsigned char *)"", 0);
      CHECK(rearm_selector(fd, &err) == REARM_ERROR, "empty file is an error");
      close(fd); }
    unlink(path);

    CHECK(is_param_partition("MAJOR=259\nPARTNAME=param\n", 20480, 20480), "param match");
    CHECK(is_param_partition("PARTNAME=param", 20480, 20480), "param match without newline");
    CHECK(!is_param_partition("PARTNAME=param\n", 20479, 20480), "size mismatch");
    CHECK(!is_param_partition("PARTNAME=up_param\n", 20480, 20480), "up_param refused");
    CHECK(!is_param_partition("PARTNAME=params\n", 20480, 20480), "params refused");
    CHECK(!is_param_partition("DEVNAME=sda7\n", 20480, 20480), "no PARTNAME");
    CHECK(!is_param_partition("", 20480, 20480), "empty uevent");

    { const char *a1[] = {"/init", "bootconfig", "nohyp_uart", NULL};
      const char *a2[] = {"/init", "--selftest", "/x", NULL};
      const char *a3[] = {"/init", NULL};
      CHECK(decide_launch(3, a1, 1) == LAUNCH_WORKER_THEN_EXEC, "pid 1 with args forks worker");
      CHECK(decide_launch(1, a3, 1) == LAUNCH_WORKER_THEN_EXEC, "pid 1 forks worker");
      CHECK(decide_launch(3, a2, 1) == LAUNCH_WORKER_THEN_EXEC, "pid 1 ignores --selftest");
      CHECK(decide_launch(3, a2, 42) == LAUNCH_SELFTEST, "selftest when not pid 1");
      CHECK(decide_launch(3, a1, 42) == LAUNCH_EXEC_ONLY, "other pid execs only");
      CHECK(decide_launch(0, NULL, 42) == LAUNCH_EXEC_ONLY, "null argv execs only"); }

    printf("rearm: %s (%d failures)\n", failures ? "FAILED" : "ok", failures);
    return failures != 0;
}
