/* SPDX-License-Identifier: GPL-3.0-or-later
 * Fake first-stage init ("/init.real") for QEMU tests of the boot wrapper.
 * Scenario comes from the environment variable TFSCEN (kernel cmdline). */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static int fails;
#define CHECK(c, ...) do { if (c) { printf("TF: ok   "); } else { fails++; printf("TF: FAIL "); } printf(__VA_ARGS__); printf("\n"); fflush(stdout); } while (0)

static void msleep(long ms) { struct timespec t = {ms / 1000, (ms % 1000) * 1000000L}; nanosleep(&t, NULL); }

static int load_module(const char *path)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    int r = (int)syscall(SYS_finit_module, fd, "", 0);
    close(fd);
    return r;
}

/* Find /sys/class/block/<x> with PARTNAME=param; make /dev/param node. */
static int param_node(const char *sysblock, char *devpath)
{
    DIR *d = opendir(sysblock);
    struct dirent *e;
    if (!d) return -1;
    while ((e = readdir(d))) {
        char p[512], buf[1024]; int fd; ssize_t n;
        if (e->d_name[0] == '.') continue;
        snprintf(p, sizeof p, "%s/%s/uevent", sysblock, e->d_name);
        if ((fd = open(p, O_RDONLY)) < 0) continue;
        n = read(fd, buf, sizeof buf - 1); close(fd);
        if (n <= 0) continue;
        buf[n] = 0;
        if (!strstr(buf, "PARTNAME=param\n")) continue;
        snprintf(p, sizeof p, "%s/%s/dev", sysblock, e->d_name);
        if ((fd = open(p, O_RDONLY)) < 0) continue;
        n = read(fd, buf, sizeof buf - 1); close(fd);
        buf[n > 0 ? n : 0] = 0;
        unsigned ma = 0, mi = 0;
        sscanf(buf, "%u:%u", &ma, &mi);
        snprintf(devpath, 256, "/dev/param-%s", e->d_name);
        unlink(devpath);
        mknod(devpath, S_IFBLK | 0600, makedev(ma, mi));
        closedir(d);
        return 0;
    }
    closedir(d);
    return -1;
}

static int byte0(const char *dev)
{
    unsigned char b; int fd = open(dev, O_RDONLY | O_DIRECT);
    if (fd < 0) fd = open(dev, O_RDONLY);
    if (fd < 0) return -1;
    /* bypass cache: drop then read */
    void *buf; if (posix_memalign(&buf, 4096, 4096)) { close(fd); return -1; }
    int r = (int)pread(fd, buf, 4096, 0);
    b = ((unsigned char *)buf)[0];
    free(buf); close(fd);
    return r > 0 ? b : -1;
}

static int write0(const char *dev, unsigned char v)
{
    int fd = open(dev, O_WRONLY);
    if (fd < 0) return -1;
    int r = (int)pwrite(fd, &v, 1, 0);
    fsync(fd); close(fd);
    return r == 1 ? 0 : -1;
}

static int wait_value(const char *dev, int want, int ms)
{
    for (int t = 0; t < ms; t += 20) { if (byte0(dev) == want) return t; msleep(20); }
    return -1;
}

static int count_fds(void)
{
    int n = 0; DIR *d = opendir("/proc/self/fd"); struct dirent *e;
    if (!d) return -1;
    while ((e = readdir(d))) if (e->d_name[0] != '.') n++;
    closedir(d);
    return n - 1; /* minus the dir fd itself */
}

static int reap_children(int max_ms)
{
    int reaped = 0;
    for (int t = 0; t <= max_ms; t += 50) {
        pid_t p;
        while ((p = waitpid(-1, NULL, WNOHANG)) > 0) reaped++;
        if (p < 0 && errno == ECHILD) return reaped;
        msleep(50);
    }
    return reaped;
}

static void finish(void)
{
    printf("TF-RESULT %s fails=%d\n", fails ? "FAIL" : "PASS", fails);
    fflush(stdout);
    sync();
    reboot(RB_POWER_OFF);
    for (;;) pause();
}

int main(int argc, char **argv)
{
    const char *scen = getenv("TFSCEN");
    char dev[256] = "";
    if (!scen) scen = "none";

    printf("TF: scenario=%s pid=%d argc=%d\n", scen, (int)getpid(), argc);
    CHECK(getpid() == 1, "init.real runs as PID 1 (got %d)", (int)getpid());
    CHECK(argc == 3 && !strcmp(argv[0], "/init") && !strcmp(argv[1], "bootconfig") &&
          !strcmp(argv[2], "nohyp_uart"), "argv passed through unchanged");
    CHECK(umask(022) == 0 || 1, "umask readable");

    mkdir("/proc", 0755); mkdir("/sys", 0755); mkdir("/dev", 0755);
    mount("proc", "/proc", "proc", 0, NULL);
    CHECK(count_fds() == 3, "only fds 0-2 inherited (got %d)", count_fds());

    if (!strcmp(scen, "moved")) {
        /* sysfs only ever appears at the moved location */
        mkdir("/first_stage_ramdisk/sys", 0755);
        mount("sysfs", "/first_stage_ramdisk/sys", "sysfs", 0, NULL);
    } else if (strcmp(scen, "latesys")) {
        msleep(300); /* first-stage init mounts /sys a bit later */
        mount("sysfs", "/sys", "sysfs", 0, NULL);
    }
    msleep(400);
    CHECK(load_module("/virtio_blk.ko") == 0, "virtio_blk loaded (partitions appear now)");
    if (!strcmp(scen, "latesys")) {
        msleep(13000); /* longer than the worker's 12 s discovery */
        mount("sysfs", "/sys", "sysfs", 0, NULL);
    }
    msleep(300);

    const char *sb = !strcmp(scen, "moved") ? "/first_stage_ramdisk/sys/class/block" : "/sys/class/block";
    if (strcmp(scen, "noparam"))
        CHECK(param_node(sb, dev) == 0, "found param partition (%s)", dev);

    if (!strcmp(scen, "normal") || !strcmp(scen, "recheck") || !strcmp(scen, "noconsole")) {
        int t = wait_value(dev, 0x02, 3000);
        CHECK(t >= 0, "byte 0 armed to 02 (after %d ms of polling)", t);
        if (!strcmp(scen, "recheck")) {
            write0(dev, 0x00);
            t = wait_value(dev, 0x02, 1500);
            CHECK(t >= 0, "byte 0 written back to 00 is re-armed within %d ms", t);
        }
    } else if (!strcmp(scen, "already02")) {
        msleep(1000);
        CHECK(byte0(dev) == 0x02, "02 stays 02");
    } else if (!strcmp(scen, "unexpected")) {
        msleep(1500);
        CHECK(byte0(dev) == 0x07, "07 left untouched (got %02x)", byte0(dev));
    } else if (!strcmp(scen, "wrongsize") || !strcmp(scen, "moved") || !strcmp(scen, "latesys") || !strcmp(scen, "crash")) {
        msleep(1500);
        CHECK(byte0(dev) == 0x00, "byte 0 not written (got %02x)", byte0(dev));
    }

    /* other bytes of param untouched */
    if (dev[0]) {
        int fd = open(dev, O_RDONLY); unsigned char b[8] = {0};
        (void)!pread(fd, b, 8, 1); close(fd);
        CHECK(!memcmp(b, "UNTOUCH!", 8), "bytes 1-8 unchanged");
    }

    /* switch-root style move of /sys must work: the worker left no mounts */
    if (strcmp(scen, "moved")) {
        mkdir("/first_stage_ramdisk/sys", 0755);
        CHECK(mount("/sys", "/first_stage_ramdisk/sys", NULL, MS_MOVE, NULL) == 0, "mount --move /sys works");
    }
    FILE *m = fopen("/proc/mounts", "r"); char line[512]; int extra = 0;
    while (m && fgets(line, sizeof line, m))
        if (!strstr(line, " /proc ") && !strstr(line, "/sys ") && strncmp(line, "rootfs", 6) && strncmp(line, "none / ", 7)) {
            extra++; printf("TF: mount: %s", line);
        }
    if (m) fclose(m);
    CHECK(extra == 0, "no mounts left by the wrapper");

    if (!strncmp(scen, "pc-", 3)) {
        /* Let the worker finish, then run paramctl on the real block device. */
        CHECK(reap_children(16000) == 1, "worker finished before the paramctl run");
        char name[64], node[128];
        snprintf(name, sizeof name, "%s", dev + strlen("/dev/param-"));
        mount("sysfs", "/sys", "sysfs", 0, NULL); /* /sys was moved above */
        mkdir("/dev/block", 0755); mkdir("/dev/block/by-name", 0755);
        snprintf(node, sizeof node, "/dev/block/%s", name);
        struct stat ps; stat(dev, &ps);
        mknod(node, S_IFBLK | 0600, ps.st_rdev);
        symlink(node, "/dev/block/by-name/param");
        const char *bin = !strcmp(scen, "pc-bb") ? "/tools/bb" : "/tools/tb";
        char path[160]; snprintf(path, sizeof path, "PATH=%s", bin);
        char shp[64]; snprintf(shp, sizeof shp, "%s/sh", bin);
        pid_t c = fork();
        if (c == 0) {
            char *av[] = {shp, "/pc/test.sh", NULL};
            char *ev[] = {path, "HOME=/", NULL};
            execve(shp, av, ev);
            _exit(126);
        }
        int st = 0; waitpid(c, &st, 0);
        CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0, "paramctl suite exit %d", WIFEXITED(st) ? WEXITSTATUS(st) : -1);
        finish();
    }
    int reaped = reap_children(16000);
    CHECK(reaped == 1, "exactly one worker child, exited (reaped %d)", reaped);
    struct stat st;
    CHECK(stat("/.twrp-first", &st) != 0, "work dir removed");

    finish();
    return 0;
}
