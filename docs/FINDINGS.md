# Findings

Observations on one recent Samsung model with a Qualcomm SoC, with TWRP
3.7.1 in `RECOVERY`. They were made on two kinds of setup:

- **bench**: a phone with its battery;
- **headless**: a battery-less board powered over USB.

Each finding is marked:

- **proven**: reproduced several times, on several devices or runs;
- **observed**: seen, but not often enough to call proven;
- **unknown**: not tested, or not understood.

## The `param` partition

`/dev/block/by-name/param`, 10,485,760 bytes on this model.

| Offset | Size | Meaning | Values |
| --- | --- | --- | --- |
| `0x000000` | 1 | boot selector | `00` normal, `02` recovery |
| `0x900000` | 4 | debug level (ASCII) | `DLOW`, `DMID`, `DHIG` |
| `0x9003f4` | 1 | force upload | `00` off, `05` on |

No checksum covers byte 0: changing it alone is enough. The kernel's own
`param` structure on related Samsung kernels starts at `0x900000`, so byte 0
appears to belong to the bootloader only.

## Boot decisions

- **proven, headless:** with the selector at `02`, a clean cold power-on
  starts recovery. Recovery accepts `adb` about a minute after power returns.
  This held on several devices.
- **proven, bench:** a fatal reset during early boot (for example a broken
  system or vendor image) still honours `02`: the bootloader logs a hard reset
  and the recovery flag, and starts recovery. If the selector is `02` at the
  moment of the reset, the device ends up in recovery.
- **proven, bench:** after a normal reboot, the selector reads `00` by the
  time the kernel starts, and the device boots Android. What writes that `00`
  is **unknown**. This is why the selector must be armed again on every boot.
- **proven, bench:** with the selector at `02` and a USB cable attached, a
  shutdown (`adb reboot -p` from recovery, or the Android power menu) powers
  back on from the cable and lands in recovery.
- **observed (3 times, one headless device):** a cold power cut while the
  selector was `00`, with the cable attached, ended in charger mode.
- **observed (headless):** with the selector armed only by a vendor init
  service (run at the `init` trigger), a power cut in roughly the first 30
  seconds after a warm boot landed in charger mode. The wrapper arms it about
  one second after the kernel starts, which shrinks that window.
- **observed (once, headless):** a `reboot` from recovery on a battery-less
  board powered over USB started in charger mode. On that board a separate
  vendor init service, which also arms the selector, leaves charger mode by
  rebooting about 6 s into the boot. That reboot set the selector back to
  `00`, so a power cut a few seconds later landed in Android. Whether charger
  mode reboots by itself without such a service is **unknown**.
- **hypothesis:** putting the above together, the selector is kept by a
  power cut, a shutdown and a fatal reset, and only a clean reboot brings it
  back to `00`. The reset is therefore likely on the clean-reboot path: the
  kernel's restart code, or the bootloader acting on how the last boot ended.
  Not tested. A way to tell them apart: arm `02` from recovery, then compare
  `reboot`, `echo b > /proc/sysrq-trigger` and a forced panic, reading the
  bootloader's `PARAM Flag` line after each.
- **unknown:** whether the standard Android bootloader message in `misc`
  (`boot-recovery`) is honoured on a cold power-on on this model. If it is,
  it would be a more portable mechanism.
- **unknown:** whether `reboot recovery` from Android reaches recovery on this
  model. It was not characterised.

## Reading what the bootloader decided

From recovery, the end of `/proc/last_kmsg` holds the bootloader's own log
of the last boot:

- `PARAM Flag is PARAM_BOOT_RECOVERY_ENTER`: the selector was `02`.
- `PARAM Flag is PARAM_BOOT_CHARGING`: the selector was `00`.
- `PonReason.HARD_RESET = 1` after a fatal reset or a key-combo reset, `0`
  after a power cut. A clean `reboot` was also seen with `1`, so never use it
  alone to diagnose a crash.
- A line like `[SAPA] PARAM=0` is **not** the selector; it reads `0` even
  when the selector is `02`.
- `/proc/reset_reason` gave the same value in every case and tells nothing.

## Debug level and upload mode

- **observed:** with `debug_level` at `DMID`, a kernel panic went into upload
  mode, which waits for a USB host and never reboots. On a headless device
  that is a dead end.
- **observed once:** writing `param` with Heimdall changed `debug_level` to
  `DMID`.
- Keep `DLOW` and `force_upload` at `00`. `paramctl` reports both and never
  writes them.

## Arming from the boot image

The wrapper in `wrapper/` sets the selector from the boot ramdisk, before
the stock init has finished its first stage.

- **proven, bench:** an earlier implementation of the same design set it 32
  to 80 ms before the fatal reset caused by a deliberately broken system or
  vendor image, four runs each, and the device came back in recovery. It is
  a race, not a guarantee.
- **observed, headless:** the same implementation handled normal boots, and
  power cuts after an Android hang returned the device to recovery. The
  broken-image case was not tried without a battery.
- The kernel on this model starts PID 1 with arguments (`bootconfig ...`).
  A wrapper that only works without arguments never runs.
- A wrapper must not leave a mount behind (the stock init's switch-root then
  fails on every boot), and must never reboot from `/init` (that caused a
  reset loop).
- **tested in a VM:** this repository's rewrite runs as PID 1 on a Linux
  aarch64 kernel in QEMU (`tests/vm/run.py`, 12 scenarios). A stock
  first-stage init from the tested model also started normally behind it
  there (it then stopped, as expected, for lack of the phone's hardware).
- **observed (once, headless):** this rewrite ran on a battery-less phone of
  the tested model. The patched boot image booted through to Android's init
  services. The worker logged `twrp-first: t=1.068 selector was 00 ->
  armed-00-to-02`, and a vendor service that also checks the selector then
  found it already at `02`. After a later power cut the bootloader logged
  `PARAM_BOOT_RECOVERY_ENTER` and started recovery. A crash right after the
  byte is set has not been tried with this rewrite.
