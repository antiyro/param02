# Device report

To add a device to `bin/known-devices.txt`, open an issue with the
following. Run every command as root from recovery unless noted.

1. Model and bootloader version: `getprop ro.product.model` (from Android)
   and `getprop ro.boot.bootloader`.
2. `param` size: `paramctl status` (the `param size` line), or
   `cat /sys/class/block/$(basename $(readlink -f /dev/block/by-name/param))/size`
   (sectors of 512 bytes).
3. `paramctl status` output, before and after `paramctl arm`.
4. With the selector at `02`: cut power completely (battery out or
   battery-less board), wait 30 seconds, power on. Did recovery start?
   Repeat at least three times.
5. The bootloader lines from the end of `/proc/last_kmsg` after one of those
   power-ons: only the lines containing `PARAM Flag` and `PonReason`.
6. Optional: the same test with the selector at `00`. What started?
7. If you installed the wrapper: its `twrp-first:` lines from the kernel log
   (`dmesg | grep twrp-first` with root in Android, or
   `grep -a twrp-first /proc/last_kmsg` from recovery after a reboot).

## Before you post

- **Remove identifiers**: serial number, IMEI, MAC addresses, Wi-Fi names,
  account names, host names and IP addresses. They can appear in
  `last_kmsg`, `getprop` and `adb devices -l` output.
- **Never post a `param` dump.** It may hold device-specific data.
- Strip metadata from photos and screenshots (`exiftool -all= file.jpg`).
