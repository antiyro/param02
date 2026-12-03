#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Boot the wrapper as PID 1 in an aarch64 QEMU VM, one scenario per boot.

A fake first-stage init (harness.c, installed as /init.real) mounts /sys,
loads the disk driver late as a phone does, and checks what the wrapper did
to a real GPT partition named "param". Two more scenarios run paramctl on
that block device under busybox (like TWRP) and toybox + mksh (like Android).

Needs: qemu-system-aarch64, zig, curl, cpio, python3. Downloads an Alpine
aarch64 kernel, a static toybox and mksh into tests/vm/.cache on first run.
Usage: tests/vm/run.py [scenario ...]
"""
import gzip, os, platform, re, shutil, struct, subprocess, sys, tarfile, uuid, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CACHE = HERE / ".cache"
MiB = 1024 * 1024
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.23"
DOWNLOADS = {
    "vmlinuz-virt": f"{ALPINE}/releases/aarch64/netboot/vmlinuz-virt",
    "initramfs-virt": f"{ALPINE}/releases/aarch64/netboot/initramfs-virt",
    "mksh.apk": f"{ALPINE}/main/aarch64/mksh-59c-r4.apk",
    "toybox-aarch64": "https://landley.net/toybox/bin/toybox-aarch64",
}


def fetch():
    CACHE.mkdir(exist_ok=True)
    for name, url in DOWNLOADS.items():
        if not (CACHE / name).exists():
            subprocess.run(["curl", "-sSfL", "-o", str(CACHE / name), url], check=True)
    rd = CACHE / "alpine-initramfs"
    if not rd.exists():
        rd.mkdir()
        data = gzip.decompress((CACHE / "initramfs-virt").read_bytes())
        subprocess.run(["cpio", "-id", "--quiet"], input=data, cwd=rd, check=True)
    if not (CACHE / "mksh").exists():
        with tarfile.open(CACHE / "mksh.apk") as t:
            (CACHE / "mksh").write_bytes(t.extractfile("bin/mksh").read())


def build():
    flags = ["-std=c11", "-Os", "-Wall", "-Wextra", "-Werror", "-static", "-DPARAM_SECTORS=20480", "-s"]
    src = [str(REPO / "wrapper/main.c"), str(REPO / "wrapper/rearm.c")]
    zig = ["zig", "cc", "-target", "aarch64-linux-musl"]
    subprocess.run(zig + flags + ["-o", str(CACHE / "init")] + src, check=True)
    subprocess.run(zig + flags + ["-DTWRP_FIRST_TEST_CRASH_WORKER", "-o", str(CACHE / "init-crash")] + src, check=True)
    subprocess.run(zig + ["-static", "-O2", "-Wall", "-o", str(CACHE / "harness"), str(HERE / "harness.c")], check=True)
    shim = zig + ["-static", "-O2", "-Wall", str(HERE / "noconsole.c")]
    subprocess.run(shim + ["-DCLOSE_STDIO", "-o", str(CACHE / "close-stdio")], check=True)
    subprocess.run(shim + ["-o", str(CACHE / "reopen-console")], check=True)


def gpt_disk(path, parts, size=48 * MiB):
    """parts: [(name, size_bytes, first_bytes)] -> raw GPT disk image."""
    sec, n_sec = 512, size // 512
    entries = bytearray(128 * 128)
    lba = 2048
    for i, (name, psize, _) in enumerate(parts):
        first, last = lba, lba + psize // sec - 1
        entries[i * 128:(i + 1) * 128] = (
            uuid.UUID("0fc63daf-8483-4772-8e79-3d69d8477de4").bytes_le + uuid.uuid4().bytes_le +
            struct.pack("<QQQ", first, last, 0) + name.encode("utf-16-le").ljust(72, b"\0"))
        lba = last + 1
    ecrc = zlib.crc32(bytes(entries))

    def header(cur, backup, at):
        h = bytearray(struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x10000, 92, 0, 0, cur, backup,
                                  34, n_sec - 34, uuid.uuid4().bytes_le, at, 128, 128, ecrc))
        struct.pack_into("<I", h, 16, zlib.crc32(bytes(h)))
        return bytes(h).ljust(sec, b"\0")

    with open(path, "wb") as f:
        f.truncate(size)
        mbr = bytearray(sec)
        mbr[446:462] = struct.pack("<BBBBBBBBII", 0, 0, 2, 0, 0xEE, 0xFF, 0xFF, 0xFF, 1, n_sec - 1)
        mbr[510:512] = b"\x55\xaa"
        for off, data in ((0, mbr), (sec, header(1, n_sec - 1, 2)), (2 * sec, entries),
                          ((n_sec - 33) * sec, entries), ((n_sec - 1) * sec, header(n_sec - 1, 1, n_sec - 33))):
            f.seek(off)
            f.write(data)
        lba = 2048
        for _, psize, first in parts:
            f.seek(lba * sec)
            f.write(first)
            lba += psize // sec


def newc(entries):
    out = bytearray()
    for ino, (name, mode, data) in enumerate(entries + [("TRAILER!!!", 0, b"")], 1):
        n = name.encode()
        rmaj, rmin = (5, 1) if name == "dev/console" else (0, 0)
        fields = [ino, mode, 0, 0, 1, 0, len(data), 0, 0, rmaj, rmin, len(n) + 1, 0]
        rec = b"070701" + b"".join(b"%08x" % v for v in fields) + n + b"\0"
        rec += b"\0" * (-len(rec) % 4) + data
        out += rec + b"\0" * (-len(rec) % 4)
    return bytes(out) + b"\0" * (-len(out) % 512)


def initramfs(name, init, extra=(), noconsole=False):
    d, x = 0o040755, 0o100750
    virtio = next((CACHE / "alpine-initramfs").rglob("virtio_blk.ko")).read_bytes()
    if noconsole:  # /init closes fds 0-2, then the wrapper runs as PID 1
        boot = [("init", x, (CACHE / "close-stdio").read_bytes()),
                ("init.wrapper", x, (CACHE / init).read_bytes()),
                ("init.real", x, (CACHE / "reopen-console").read_bytes()),
                ("init.harness", x, (CACHE / "harness").read_bytes())]
    else:
        boot = [("init", x, (CACHE / init).read_bytes()),
                ("init.real", x, (CACHE / "harness").read_bytes())]
    ents = [("dev", d, b""), ("dev/console", 0o020600, b""), ("proc", d, b""), ("sys", d, b""),
            ("first_stage_ramdisk", d, b""), ("system", d, b"")] + boot + [
            ("virtio_blk.ko", 0o100644, virtio)] + list(extra)
    p = CACHE / name
    p.write_bytes(gzip.compress(newc(ents), 6))
    return p


def tools():
    d, f, l = 0o040755, 0o100755, 0o120777
    rd = CACHE / "alpine-initramfs"
    applets = ("dd od wc head readlink cat id mkdir rmdir sleep date sha256sum cut sync dirname "
               "mv tail cmp grep printf sed echo rm ls blockdev").split()
    getprop = lambda sh: f'#!{sh}\necho "${{FAKE_BL:-TESTBL}}"\n'.encode()
    e = [("lib", d, b""), ("lib/ld-musl-aarch64.so.1", f, (rd / "lib/ld-musl-aarch64.so.1").read_bytes()),
         ("tools", d, b""), ("tools/bb", d, b""), ("tools/tb", d, b""), ("tmp", d, b""),
         ("tools/busybox", f, (rd / "bin/busybox").read_bytes()),
         ("tools/toybox", f, (CACHE / "toybox-aarch64").read_bytes()),
         ("tools/mksh", f, (CACHE / "mksh").read_bytes()),
         ("tools/bb/sh", l, b"/tools/busybox"), ("tools/tb/sh", l, b"/tools/mksh"),
         ("tools/bb/getprop", f, getprop("/tools/bb/sh")), ("tools/tb/getprop", f, getprop("/tools/tb/sh")),
         ("pc", d, b""), ("pc/paramctl", f, (REPO / "bin/paramctl").read_bytes()),
         ("pc/known-devices.txt", 0o100644, b"TESTBL 10485760 vm\n"),
         ("pc/test.sh", 0o100644, (HERE / "paramctl-test.sh").read_bytes())]
    for a in applets:
        e += [(f"tools/bb/{a}", l, b"/tools/busybox"), (f"tools/tb/{a}", l, b"/tools/toybox")]
    return e


def first(v):
    return bytes([v]) + b"UNTOUCH!"


SCENARIOS = {
    "normal":     [("boot", 4 * MiB, b"x"), ("param", 10 * MiB, first(0x00))],
    "recheck":    [("param", 10 * MiB, first(0x00))],
    "already02":  [("param", 10 * MiB, first(0x02))],
    "unexpected": [("param", 10 * MiB, first(0x07))],
    "wrongsize":  [("param", 9 * MiB, first(0x00))],
    "noparam":    [("boot", 4 * MiB, b"x"), ("up_param", 10 * MiB, first(0x00))],
    "moved":      [("param", 10 * MiB, first(0x00))],
    "latesys":    [("param", 10 * MiB, first(0x00))],
    "crash":      [("param", 10 * MiB, first(0x00))],
    "noconsole":  [("param", 10 * MiB, first(0x00))],
    "pc-bb":      [("param", 10 * MiB, first(0x07))],
    "pc-tb":      [("param", 10 * MiB, first(0x07))],
}


def accel():
    if platform.system() == "Darwin":
        return ["-cpu", "host", "-accel", "hvf"]
    if platform.machine() == "aarch64" and os.access("/dev/kvm", os.W_OK):
        return ["-cpu", "host", "-accel", "kvm"]
    return ["-cpu", "max", "-accel", "tcg"]


def run(scen, initrd):
    disk = CACHE / f"disk-{scen}.img"
    gpt_disk(disk, SCENARIOS[scen])
    cmd = ["qemu-system-aarch64", "-M", "virt", *accel(), "-m", "384", "-nographic", "-no-reboot",
           "-kernel", str(CACHE / "vmlinuz-virt"), "-initrd", str(initrd),
           "-append", f"console=ttyAMA0 panic=-1 loglevel=7 TFSCEN={scen} -- bootconfig nohyp_uart",
           "-drive", f"if=none,file={disk},format=raw,id=d0", "-device", "virtio-blk-pci,drive=d0"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=180).stdout.decode(errors="replace")
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") + "\nTIMEOUT"
    disk.unlink()
    (CACHE / f"log-{scen}.txt").write_text(out)
    shown = [l for l in out.splitlines() if l.startswith(("TF", "PC")) or "twrp-first" in l or "panic" in l]
    m = re.search(r"TF-RESULT (\w+)", out)
    verdict = m.group(1) if m else "NO-RESULT"
    # Every path of the worker logs to kmsg, except the test build that crashes it.
    if verdict == "PASS" and scen != "crash" and "twrp-first:" not in out:
        verdict, shown = "NO-KMSG-LOG", shown + ["no twrp-first line in the kernel log"]
    return verdict, shown


def main():
    for tool in ("qemu-system-aarch64", "zig", "curl", "cpio"):
        if not shutil.which(tool):
            sys.exit(f"missing {tool}")
    fetch()
    build()
    plain = initramfs("initramfs.cpio.gz", "init")
    crash = initramfs("initramfs-crash.cpio.gz", "init-crash")
    pc = initramfs("initramfs-pc.cpio.gz", "init", tools())
    nocons = initramfs("initramfs-noconsole.cpio.gz", "init", noconsole=True)
    results = []
    for scen in sys.argv[1:] or SCENARIOS:
        initrd = {"crash": crash, "noconsole": nocons}.get(scen, pc if scen.startswith("pc-") else plain)
        verdict, shown = run(scen, initrd)
        print(f"=== {scen}: {verdict}")
        for line in shown:
            print("   ", line)
        results.append(verdict == "PASS")
    print(f"vm: {sum(results)}/{len(results)} scenarios passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
