#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the boot-first wrapper into a boot image you dumped yourself.

The stock ramdisk ``init`` is renamed ``init.real`` and the wrapper becomes
``init``. Nothing else changes: the header (except the ramdisk size), the
kernel and every other ramdisk entry are kept byte for byte, and the ramdisk is
recompressed in its original format. The result is checked by unpacking it
again before it is written.

Supported: boot or init_boot images with header version 3 or 4 (the layout
used by Android 11+ devices), holding one newc cpio archive compressed with
lz4 (legacy format, the one the kernel decodes) or gzip, or uncompressed.
Anything else is refused.

Everything after the image content (an AVB footer, a vendor trailer) is
dropped and reported: the patched image is unsigned and needs vbmeta with
verification disabled. This tool never touches a device.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

PAGE = 4096
MAGIC = b"ANDROID!"
RAMDISK_SIZE_OFFSET = 12
HEADER_VERSION_OFFSET = 40
V4_SIGNATURE_SIZE_OFFSET = 1580
S_IFMT, S_IFREG = 0o170000, 0o100000


class PatchError(Exception):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


# ---- header -----------------------------------------------------------------

def parse_header(img: bytes) -> dict:
    if len(img) < PAGE or img[:8] != MAGIC:
        raise PatchError("not an Android boot image (no ANDROID! magic)")
    kernel_size, ramdisk_size = struct.unpack_from("<2I", img, 8)
    version = struct.unpack_from("<I", img, HEADER_VERSION_OFFSET)[0]
    if version not in (3, 4):
        raise PatchError(f"header version {version} is not supported (only 3 and 4)")
    signature_size = 0
    if version == 4:
        signature_size = struct.unpack_from("<I", img, V4_SIGNATURE_SIZE_OFFSET)[0]
    if signature_size:
        raise PatchError("image carries a boot signature; refusing to drop it silently")
    kernel_off = PAGE
    ramdisk_off = kernel_off + align(kernel_size, PAGE)
    end = ramdisk_off + align(ramdisk_size, PAGE)
    if ramdisk_size == 0:
        raise PatchError("image has no ramdisk (on some devices it is in init_boot)")
    if ramdisk_off + ramdisk_size > len(img):
        raise PatchError("image is truncated")
    return {"version": version, "kernel_size": kernel_size,
            "ramdisk_size": ramdisk_size, "kernel_off": kernel_off,
            "ramdisk_off": ramdisk_off, "content_end": end}


def has_avb_footer(img: bytes) -> bool:
    return len(img) >= 64 and img[-64:-60] == b"AVBf"


# ---- ramdisk compression ----------------------------------------------------

def detect_format(blob: bytes) -> str:
    if blob[:4] == b"\x02\x21\x4c\x18":
        return "lz4-legacy"
    if blob[:4] == b"\x04\x22\x4d\x18":
        raise PatchError("ramdisk uses the lz4 frame format, which this tool does not rewrite")
    if blob[:2] == b"\x1f\x8b":
        return "gzip"
    if blob[:6] in (b"070701", b"070702"):
        return "none"
    raise PatchError(f"unknown ramdisk compression (magic {blob[:4].hex()})")


def need_lz4() -> str:
    lz4 = shutil.which("lz4")
    if not lz4:
        raise PatchError("this ramdisk is lz4-compressed: install the lz4 tool")
    return lz4


def decompress(blob: bytes, fmt: str) -> bytes:
    if fmt == "none":
        return blob
    if fmt == "gzip":
        return gzip.decompress(blob)
    return subprocess.run([need_lz4(), "-d", "-c"], input=blob,
                          stdout=subprocess.PIPE, check=True).stdout


def compress(data: bytes, fmt: str) -> bytes:
    if fmt == "none":
        return data
    if fmt == "gzip":
        return gzip.compress(data, compresslevel=9, mtime=0)
    return subprocess.run([need_lz4(), "-l", "-9", "-f", "-c"], input=data,
                          stdout=subprocess.PIPE, check=True).stdout


# ---- newc cpio --------------------------------------------------------------

HEX8 = re.compile(rb"[0-9a-fA-F]{8}")
BLOCKS_LINE = re.compile(rb"\0*[0-9]+ blocks\n\0*")


def cpio_decode(raw: bytes):
    """Returns ([(magic, fields[13], name, data)], trailing bytes).

    The trailing bytes must be zero padding: a second archive is refused."""
    pos, entries = 0, []
    while True:
        magic = raw[pos:pos + 6]
        if magic not in (b"070701", b"070702"):
            raise PatchError(f"bad cpio header at offset {pos}")
        fields = []
        for i in range(13):
            field = raw[pos + 6 + 8 * i:pos + 14 + 8 * i]
            if not HEX8.fullmatch(field):
                raise PatchError(f"bad cpio header field at offset {pos}")
            fields.append(int(field, 16))
        name_len, data_len = fields[11], fields[6]
        name_start = pos + 110
        name = raw[name_start:name_start + name_len]
        if len(name) != name_len or not name.endswith(b"\0"):
            raise PatchError("bad cpio entry name")
        data_start = align(name_start + name_len, 4)
        data = raw[data_start:data_start + data_len]
        if len(data) != data_len:
            raise PatchError("truncated cpio entry")
        entries.append((magic, fields, name[:-1], data))
        pos = align(data_start + data_len, 4)
        if name[:-1] == b"TRAILER!!!":
            tail = raw[pos:]
            # Zero padding, or the "<n> blocks" line some vendor builds leave
            # behind (copied as is). Anything else, such as a second archive,
            # is refused.
            if any(tail) and not BLOCKS_LINE.fullmatch(tail):
                raise PatchError("ramdisk holds more than one cpio archive; not supported")
            return entries, tail


def cpio_entry(magic: bytes, fields: list[int], name: bytes, data: bytes) -> bytes:
    f = list(fields)
    f[6], f[11] = len(data), len(name) + 1
    rec = magic + b"".join(b"%08x" % v for v in f) + name + b"\0"
    rec += b"\0" * (align(len(rec), 4) - len(rec)) + data
    return rec + b"\0" * (align(len(rec), 4) - len(rec))


def norm(name: bytes) -> bytes:
    return name[2:] if name.startswith(b"./") else name


def insert_wrapper(cpio: bytes, wrapper: bytes) -> bytes:
    entries, tail = cpio_decode(cpio)
    names = [norm(n) for _, _, n, _ in entries]
    if any(n == b".backup" or n.startswith(b".backup/") or n.startswith(b"overlay.d") for n in names):
        raise PatchError("ramdisk is already patched by a root tool (Magisk); start from the stock boot")
    if b"init.real" in names:
        raise PatchError("ramdisk already has init.real: this image looks patched already")
    if names.count(b"init") != 1:
        raise PatchError(f"expected exactly one init in the ramdisk, found {names.count(b'init')}")
    next_ino = max(f[0] for _, f, _, _ in entries) + 1
    out = bytearray()
    for magic, fields, name, data in entries:
        if norm(name) == b"init":
            if fields[1] & S_IFMT != S_IFREG:
                raise PatchError("ramdisk init is not a regular file")
            prefix = name[:-4]  # keeps "./" if the stock archive uses it
            out += cpio_entry(magic, fields, prefix + b"init.real", data)
            wf = list(fields)
            wf[0], wf[4] = next_ino, 1  # new inode, one link
            # 070702 carries a byte-sum checksum that the kernel verifies
            wf[12] = (sum(wrapper) & 0xFFFFFFFF) if magic == b"070702" else 0
            out += cpio_entry(magic, wf, name, wrapper)
        else:
            out += cpio_entry(magic, fields, name, data)
    return bytes(out + tail)


# ---- patch and verify -------------------------------------------------------

def patch(img: bytes, wrapper: bytes, partition_size: int | None) -> tuple[bytes, dict]:
    if wrapper[:4] != b"\x7fELF":
        raise PatchError("wrapper is not an ELF binary")
    h = parse_header(img)
    ramdisk = img[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]]
    fmt = detect_format(ramdisk)
    new_ramdisk = compress(insert_wrapper(decompress(ramdisk, fmt), wrapper), fmt)

    header = bytearray(img[:PAGE])
    struct.pack_into("<I", header, RAMDISK_SIZE_OFFSET, len(new_ramdisk))
    kernel = img[h["kernel_off"]:h["kernel_off"] + align(h["kernel_size"], PAGE)]
    out = bytes(header) + kernel + new_ramdisk
    out += b"\0" * (align(len(out), PAGE) - len(out))

    # The output keeps the input's length (a partition dump), or the given
    # partition size. It never grows past it.
    limit = partition_size if partition_size is not None else len(img)
    if len(out) > limit:
        raise PatchError(f"patched image ({len(out)} bytes) does not fit in {limit} bytes; "
                         "pass --partition-size with the real size of the boot partition")
    out += b"\0" * (limit - len(out))
    trailing = img[h["content_end"]:]
    info = {"format": fmt, "header_version": h["version"],
            "avb_footer_dropped": has_avb_footer(img),
            "trailing_dropped": sum(1 for b in trailing if b),
            "ramdisk_bytes": (h["ramdisk_size"], len(new_ramdisk))}
    return out, info


def verify(stock: bytes, out: bytes, wrapper: bytes, size: int) -> None:
    """Re-parse the output and compare it with the stock image, entry by entry."""
    a, b = parse_header(stock), parse_header(out)
    if len(out) != size:
        raise PatchError("output length differs from the target size")
    diff = [i for i in range(PAGE) if stock[i] != out[i]]
    if any(not RAMDISK_SIZE_OFFSET <= i < RAMDISK_SIZE_OFFSET + 4 for i in diff):
        raise PatchError(f"header bytes changed outside the ramdisk size: {diff}")
    if stock[a["kernel_off"]:a["ramdisk_off"]] != out[b["kernel_off"]:b["ramdisk_off"]]:
        raise PatchError("kernel bytes changed")
    if any(out[b["ramdisk_off"] + b["ramdisk_size"]:]):
        raise PatchError("non-zero bytes after the new ramdisk")
    old_rd = stock[a["ramdisk_off"]:a["ramdisk_off"] + a["ramdisk_size"]]
    new_rd = out[b["ramdisk_off"]:b["ramdisk_off"] + b["ramdisk_size"]]
    old_e, old_tail = cpio_decode(decompress(old_rd, detect_format(old_rd)))
    new_e, new_tail = cpio_decode(decompress(new_rd, detect_format(new_rd)))
    if old_tail != new_tail:
        raise PatchError("archive padding changed")
    expected = []
    for magic, f, name, data in old_e:
        if norm(name) == b"init":
            expected.append((magic, f, name[:-4] + b"init.real", data, "same"))
            expected.append((magic, f, name, wrapper, "wrapper"))
        else:
            expected.append((magic, f, name, data, "same"))
    if len(expected) != len(new_e):
        raise PatchError("entry count is not stock + 1")
    keep = [1, 2, 3, 5, 7, 8, 9, 10]  # mode uid gid mtime devmaj devmin rdevmaj rdevmin
    for (emagic, ef, ename, edata, kind), (magic, f, name, data) in zip(expected, new_e):
        if (magic, name, data) != (emagic, ename, edata):
            raise PatchError(f"entry {name!r} differs from what was expected")
        if [f[k] for k in keep] != [ef[k] for k in keep]:
            raise PatchError(f"metadata of {name!r} changed")
        if kind == "same" and (f[0], f[4], f[12]) != (ef[0], ef[4], ef[12]):
            raise PatchError(f"inode, links or checksum of {name!r} changed")
        if kind == "wrapper":
            if f[1] & 0o111 == 0:
                raise PatchError("wrapper entry is not executable")
            if magic == b"070702" and f[12] != sum(wrapper) & 0xFFFFFFFF:
                raise PatchError("wrapper checksum is wrong")
    if len({f[0] for _, f, _, _ in new_e}) != len(new_e):
        raise PatchError("duplicate inode numbers")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boot", type=Path, required=True, help="your boot image dump")
    ap.add_argument("--wrapper", type=Path, required=True, help="built wrapper (out/init)")
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--partition-size", type=int,
                    help="size of the boot partition in bytes (default: the dump's size)")
    args = ap.parse_args(argv)

    if args.partition_size is not None and args.partition_size <= 0:
        print("patch-boot: --partition-size must be positive", file=sys.stderr)
        return 2
    if args.output.exists() and os.path.samefile(args.output, args.boot):
        print("patch-boot: refusing to overwrite the input", file=sys.stderr)
        return 2
    try:
        stock = args.boot.read_bytes()
        wrapper = args.wrapper.read_bytes()
        out, info = patch(stock, wrapper, args.partition_size)
        verify(stock, out, wrapper, len(out))
    except (PatchError, subprocess.CalledProcessError, OSError, ValueError,
            EOFError, zlib.error, struct.error) as e:
        print(f"patch-boot: {e}", file=sys.stderr)
        return 2
    # Atomic write: temp file in the same directory, fsync, rename.
    fd, tmp = tempfile.mkstemp(dir=str(args.output.resolve().parent), prefix=".patch-boot-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, args.output)
    except OSError as e:
        os.unlink(tmp)
        print(f"patch-boot: {e}", file=sys.stderr)
        return 2
    if args.output.read_bytes() != out:
        print("patch-boot: written file differs from the verified image", file=sys.stderr)
        return 2
    print(f"input   {sha256(stock)}  {len(stock)} bytes")
    print(f"wrapper {sha256(wrapper)}  {len(wrapper)} bytes")
    print(f"output  {sha256(out)}  {len(out)} bytes")
    print(f"header v{info['header_version']}, ramdisk {info['format']}, "
          f"{info['ramdisk_bytes'][0]} -> {info['ramdisk_bytes'][1]} bytes")
    if info["avb_footer_dropped"]:
        print("note: the AVB footer was dropped; vbmeta verification must be disabled")
    if info["trailing_dropped"]:
        print(f"note: {info['trailing_dropped']} non-zero bytes after the image content were "
              "dropped (signature, AVB metadata or a vendor trailer)")
    print("verified: header, kernel and other ramdisk entries unchanged")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
