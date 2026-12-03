/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Shims for the "noconsole" scenario: a phone's kernel may start PID 1 with
 * fds 0-2 closed (no console in the ramdisk). Built twice:
 *   -DCLOSE_STDIO: the first /init, closes 0-2 and execs the wrapper;
 *   otherwise:     the wrapper's /init.real, reopens the console and execs
 *                  the harness, so the harness can report.
 * argv and envp pass through untouched, as on the phone. */
#include <fcntl.h>
#include <unistd.h>

int main(int argc, char **argv, char **envp)
{
    (void)argc;
#if defined(CLOSE_STDIO)
    close(0);
    close(1);
    close(2);
    execve("/init.wrapper", argv, envp);
#else
    int fd = open("/dev/console", O_RDWR);
    if (fd == 0) {
        dup(fd);
        dup(fd);
    }
    execve("/init.harness", argv, envp);
#endif
    _exit(126);
}
