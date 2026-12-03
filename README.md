# param02

**Cut the power, land in TWRP.**

Make a Samsung phone start its **recovery** (TWRP) whenever it is powered on
from cold. A headless device (no screen, no buttons, no battery) can then
always be reached again over root `adb` by cycling its power, even when its
Android no longer boots.

It works by setting one byte in Samsung's `param` partition. The bootloader
reads that byte on a clean cold power-on and, when it is `0x02`, starts
recovery instead of Android. After a normal reboot the byte has been seen to
read `0x00` again (what clears it is not known), so a tiny program in the
boot image sets it back to `0x02` at the very start of every boot.

> **Status: experimental.** The technique was found and checked on a single
> recent Samsung model with a Qualcomm SoC. This version has run on one
> battery-less phone of that model: the patched boot image booted, the wrapper
> set the byte 1.07 s after the kernel started, and a later power cut came
> back in TWRP. It is also tested in an aarch64 virtual machine (see
> [Tests](#tests)). Other devices are untested. Read [Risks](#risks) before
> you flash anything.

## How it works

The patched boot image keeps everything from your stock image, except that
the ramdisk's `init` is renamed `init.real` and a small static program takes
its place. When the kernel starts it as PID 1, it:

1. forks a worker, then immediately hands over to `init.real`, with the same
   arguments and environment. Boot is never delayed, and if anything goes
   wrong in the worker, the stock init still runs;
2. in the worker, waits up to 12 seconds for the `param` partition to
   appear, confirms it by name and exact size, and changes byte 0 from `00` to
   `02` (any other value is left alone), then syncs, drops the cached copy and
   reads it back from the device;
3. watches the byte for a few seconds and sets it again if it finds `00`,
   then exits.

It never reboots, never mounts anything and never writes anything else.

Because the bootloader honours `0x02` even after a fatal reset (see
[FINDINGS](docs/FINDINGS.md)), a broken system or vendor image that crashes
the boot also comes back in recovery, as long as the worker has set the byte
first. On the bench it set it 32 to 80 ms before such a crash.

| Selector (`param` byte 0) | Clean cold power-on starts |
| --- | --- |
| `0x02` | recovery |
| `0x00` | Android, or charger mode if only USB power is present |

## What is not understood

This works, but nobody knows yet why. Keep that in mind before you rely on it.

- **What sets the byte back to `00` is unknown.** A clean reboot leaves it at
  `00` by the time the kernel starts. A power cut, a shutdown and a fatal
  reset keep `02`. So the reset happens somewhere on the clean-reboot path,
  either in the kernel's restart code or in the bootloader. That is a guess
  from these observations, not a finding.
- **The few seconds of re-checking are insurance, not a fix.** They cover a
  writer during boot in case there is one. None has been identified.
- **The selector is undocumented bootloader behaviour.** A bootloader update
  can change it or drop it without notice. The device list is keyed on the
  exact bootloader version for that reason, and `paramctl` refuses other
  versions. The wrapper itself only checks the partition's name and size.
  After any firmware update, check `paramctl status` and test a power cut
  again before you trust it.

## What is in this repository

- `wrapper/`: the boot program, in C. `./build.sh` builds `out/init`, a
  static aarch64 binary, with zig or the Android NDK.
- `tools/patch-boot.py`: installs `out/init` into **your own** boot image
  dump and checks the result: header, kernel and all other ramdisk entries
  unchanged. No image is distributed here.
- `bin/paramctl`: a shell tool to show, back up, arm and disarm the
  selector by hand. It works only on bootloaders in
  [`bin/known-devices.txt`](bin/known-devices.txt), and only from a known
  value.

## Requirements

- A Samsung device with a Qualcomm SoC and a `param` partition. The list in
  [`bin/known-devices.txt`](bin/known-devices.txt) ships empty: once your
  device passes the checks in [DEVICE-REPORT](docs/DEVICE-REPORT.md), add its
  line (bootloader version from `getprop ro.boot.bootloader`, `param` size
  in bytes).
- An unlocked bootloader, and `vbmeta` with verification disabled: the
  patched boot image is not signed.
- TWRP (or another recovery with root `adb`) in the `RECOVERY` partition.
- On a computer: Python 3, the `lz4` tool, and zig or the Android NDK.
- Samsung `debug_level` set to **LOW**, and `force_upload` off. `paramctl
  status` shows both. See [Risks](#risks).
- A boot image without Magisk or another root tool in its ramdisk. Both
  replace `init`, and the patcher refuses such an image.

## Install

Every device step runs from TWRP.

```sh
# 1. Check the device ("supported: no" until your line is in known-devices.txt)
adb shell getprop ro.boot.bootloader
adb push bin/paramctl bin/known-devices.txt /tmp/
adb shell sh /tmp/paramctl status

# 2. Back up param and boot, and keep the copies off the device
adb shell sh /tmp/paramctl backup /tmp/backup
adb pull /tmp/backup
adb exec-out 'dd if=/dev/block/by-name/boot 2>/dev/null' > boot.img
adb shell sha256sum /dev/block/by-name/boot     # must match:
shasum -a 256 boot.img

# 3. Arm before touching boot: a power cut during the flash then lands in TWRP
adb shell sh /tmp/paramctl arm      # --force only if your device is not listed yet
adb shell sh /tmp/paramctl status   # the selector must read 02 before you go on

# 4. Build and patch, on the computer
./build.sh
python3 tools/patch-boot.py --boot boot.img --wrapper out/init --output boot-patched.img

# 5. Flash it and read it back from the chip, not from memory
adb push boot-patched.img /tmp/
adb shell sha256sum /tmp/boot-patched.img       # must match the "output" line
adb shell 'cat /tmp/boot-patched.img > /dev/block/by-name/boot && sync'
adb shell 'blockdev --flushbufs /dev/block/by-name/boot; echo 3 > /proc/sys/vm/drop_caches'
adb shell sha256sum /dev/block/by-name/boot     # must match the "output" line
# On any mismatch, do not reboot: write it again, or write boot.img back.

# 6. Boot Android
adb reboot
```

To test it, let Android boot fully, wait a minute, then cut the power and
restore it. The device should come back in TWRP. From TWRP, the end of
`/proc/last_kmsg` should show `PARAM Flag is PARAM_BOOT_RECOVERY_ENTER`. With
root in Android, `dmesg | grep twrp-first` shows what the worker did.

**To undo:** flash your `boot.img` backup back the same way, then
`sh paramctl disarm`.

**After a system update:** an update replaces the boot image. Dump the new
one and patch it again.

## Risks

Writing `param` or `boot` can stop a device from booting. You are
responsible for your device. In particular:

- **Test on a device you can recover by hand first.** If the patched boot
  image itself is broken, the wrapper never runs. The byte then stays at
  `0x00` after the reboot that started it, and every cold power-on boots the
  same broken image.
- **Back up `param` and `boot`** and keep the copies off the device. To
  restore `param` from TWRP:
  `dd if=param-<date>.img of=/dev/block/by-name/param`, then check its
  sha256 against the `.sha256` file.
- **Upload-mode trap.** If `debug_level` is `MID` or `HIGH`, or
  `force_upload` is on, a kernel panic goes into upload mode. Upload mode waits
  for a USB host and never reboots by itself, so a headless device is stuck
  there. Neither `paramctl` nor the wrapper changes these fields. On
  stock-based firmware the SysDump menu (`*#9900#`) has a debug-level
  setting.
- **The net has limits.**
  - Setting the byte is a race against an early crash. It won on the bench,
    but it is not a guarantee, and the crash case has not been tested
    without a battery.
  - A device that hangs, rather than crashes, needs a power cut to come
    back.
  - If power is cut before the worker has set the byte (the first second
    or so), the device lands in Android or in charger mode. Charger mode is
    invisible to `adb`. The wrapper also runs in charger mode, so the next
    cut reaches recovery.
  - Every reboot sets the byte back to `00`, including one that software
    starts a few seconds into the boot. A cut right after such a reboot
    lands in Android; the wrapper arms the byte again on that boot, so the
    next cut reaches recovery.
- **Untested devices.** Other models, other bootloader versions, and Exynos
  variants may use a different `param` layout. The wrapper only writes to a
  partition named `param` of the size it was built for (`./build.sh
  <sectors>`). `paramctl` refuses unlisted bootloaders unless you pass
  `--force`, which still never skips the value check on byte 0. Please send a
  [device report](docs/DEVICE-REPORT.md).
- **Heimdall.** In our tests Heimdall wrote only the first partition of a
  session reliably, failed on large partitions, and once flipped
  `debug_level` to `MID` while writing `param`. Prefer `dd` or `cat` from
  recovery, and check the sha256 of the whole partition before rebooting.
- Never write bootloader partitions (`abl`, `xbl`, `tz` and the others).

## Tests

```sh
tests/run.sh                 # paramctl, on a fake param image
tests/run-wrapper.sh         # wrapper logic and the real main.c, on the host
python3 -m unittest discover -s tests -p 'test_*.py'   # patch-boot.py
tests/vm/run.py              # the real thing in an aarch64 VM (below)
```

`tests/vm/run.py` boots a Linux aarch64 kernel in QEMU with the wrapper as
PID 1, a fake first-stage init behind it, and a GPT disk holding a real
partition named `param`. Its 12 scenarios check that:

- the byte is armed, re-armed if something writes `00`, and left alone when
  it holds `02`, an unknown value, or the partition has the wrong size;
- the stock init gets the kernel's arguments, only fds 0 to 2, no leftover
  mount, and can still move `/sys`;
- nothing is written when `/sys` never shows up or has already moved, and the
  boot goes on when the worker crashes;
- the worker still logs to the kernel log when PID 1 starts with fds 0 to 2
  closed, as on a phone whose ramdisk has no console;
- `paramctl` works on the block device under busybox (as in TWRP) and under
  toybox with mksh (as in Android).

It needs `qemu-system-aarch64`, `zig`, `curl` and `cpio`, and downloads an
Alpine kernel, toybox and mksh on first run.

## Contributing a device

See [docs/DEVICE-REPORT.md](docs/DEVICE-REPORT.md). A new line in
`known-devices.txt` needs a report showing the bootloader starting recovery
from a cold power-on with the selector at `0x02`.

## Not affiliated

This project is not affiliated with or endorsed by Samsung. "Samsung" is a
trademark of Samsung Electronics, used here only to say which devices this
is about. TWRP is a project of Team Win.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
