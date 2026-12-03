# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for tools/patch-boot.py on synthetic boot images.

Run: python3 -m unittest discover -s tests -p 'test_*.py'
"""
import importlib.util
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("patch_boot", ROOT / "tools" / "patch-boot.py")
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)

WRAPPER = b"\x7fELF" + b"wrapper-binary" * 50
STOCK_INIT = b"\x7fELF" + b"stock-init" * 300


def cpio(entries, dot=True):
    """entries: [(name, mode, data)] -> newc archive with trailer."""
    out = bytearray()
    for ino, (name, mode, data) in enumerate(entries + [("TRAILER!!!", 0, b"")], 1):
        n = (("./" + name) if dot and name != "TRAILER!!!" else name).encode()
        fields = [ino, mode, 0, 0, 1, 1700000000, len(data), 0, 0, 0, 0, len(n) + 1, 0]
        out += pb.cpio_entry(b"070701", fields, n, data)
    out += b"\0" * (512 - len(out) % 512)
    return bytes(out)


def boot_image(ramdisk, version=4, pad_to=None, avb=False, signature=0):
    kernel = b"KERNEL" * 1000
    header = bytearray(pb.PAGE)
    header[:8] = pb.MAGIC
    struct.pack_into("<4I", header, 8, len(kernel), len(ramdisk), 0x1234, 1584)
    struct.pack_into("<I", header, 40, version)
    header[44:60] = b"console=ttyMSM0 "
    if version == 4:
        struct.pack_into("<I", header, 1580, signature)
    img = bytes(header) + kernel + b"\0" * (pb.align(len(kernel), pb.PAGE) - len(kernel))
    img += ramdisk + b"\0" * (pb.align(len(ramdisk), pb.PAGE) - len(ramdisk))
    if pad_to:
        img += b"\0" * (pad_to - len(img))
    if avb:
        img = img[:-64] + b"AVBf" + b"\x01" * 60
    return img


ARCHIVE = [("init", 0o100750, STOCK_INIT), ("system", 0o040755, b""),
           ("first_stage_ramdisk", 0o040755, b""), ("system/bin/x", 0o100644, b"data")]


@unittest.skipUnless(shutil.which("lz4"), "lz4 tool missing")
class Lz4(unittest.TestCase):
    def test_legacy_roundtrip_and_layout(self):
        rd = pb.compress(cpio(ARCHIVE), "lz4-legacy")
        img = boot_image(rd, pad_to=8 * 1024 * 1024, avb=True)
        out, info = pb.patch(img, WRAPPER, None)
        pb.verify(img, out, WRAPPER, len(out))
        self.assertEqual(info["format"], "lz4-legacy")
        self.assertTrue(info["avb_footer_dropped"])
        self.assertEqual(len(out), len(img), "a partition dump keeps its size")
        self.assertNotIn(b"AVBf", out[-64:])

    def test_frame_refused(self):
        rd = subprocess.run(["lz4", "-9", "-f", "-c"], input=cpio(ARCHIVE),
                            stdout=subprocess.PIPE, check=True).stdout
        with self.assertRaises(pb.PatchError) as cm:
            pb.patch(boot_image(rd), WRAPPER, None)
        self.assertIn("frame", str(cm.exception))


class Formats(unittest.TestCase):
    def check(self, fmt, dot=True, version=4):
        img = boot_image(pb.compress(cpio(ARCHIVE, dot), fmt), version=version, pad_to=1024 * 1024)
        out, info = pb.patch(img, WRAPPER, None)
        pb.verify(img, out, WRAPPER, len(out))
        self.assertEqual(info["format"], fmt)
        h = pb.parse_header(out)
        rd = out[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]]
        entries, _ = pb.cpio_decode(pb.decompress(rd, fmt))
        names = [n for _, _, n, _ in entries]
        prefix = b"./" if dot else b""
        self.assertIn(prefix + b"init", names)
        self.assertIn(prefix + b"init.real", names)
        init = [e for e in entries if e[2] == prefix + b"init"][0]
        self.assertEqual(init[1][1], 0o100750, "wrapper keeps the stock mode")
        self.assertEqual(len(set(f[0] for _, f, _, _ in entries)), len(entries), "inodes unique")
        return img, out

    def test_gzip(self):
        self.check("gzip")

    def test_uncompressed(self):
        self.check("none")

    def test_names_without_dot(self):
        self.check("gzip", dot=False)

    def test_header_v3(self):
        self.check("gzip", version=3)

    def test_only_ramdisk_size_changes_in_header(self):
        img, out = self.check("gzip")
        diff = [i for i in range(pb.PAGE) if img[i] != out[i]]
        self.assertTrue(all(12 <= i < 16 for i in diff), diff)
        k_end = pb.PAGE + pb.align(6000, pb.PAGE)
        self.assertEqual(img[pb.PAGE:k_end], out[pb.PAGE:k_end])


class Crc(unittest.TestCase):
    def test_070702_checksum_is_the_wrappers(self):
        raw = bytearray(cpio(ARCHIVE))
        # turn every header into 070702 with a correct checksum
        entries, tail = pb.cpio_decode(bytes(raw))
        out = b""
        for _, f, n, d in entries:
            f = list(f); f[12] = sum(d) & 0xFFFFFFFF
            out += pb.cpio_entry(b"070702", f, n, d)
        img = boot_image(pb.compress(out + tail, "gzip"))
        res, _ = pb.patch(img, WRAPPER, None)
        pb.verify(img, res, WRAPPER, len(res))
        h = pb.parse_header(res)
        new, _ = pb.cpio_decode(pb.decompress(res[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]], "gzip"))
        for _, f, n, d in new:
            self.assertEqual(f[12], sum(d) & 0xFFFFFFFF, n)


class Verify(unittest.TestCase):
    """verify() must reject outputs that a careless patch could produce."""
    def setUp(self):
        self.img = boot_image(pb.compress(cpio(ARCHIVE), "gzip"), pad_to=64 * 1024)
        self.out, _ = pb.patch(self.img, WRAPPER, None)

    def rebuild(self, mutate):
        h = pb.parse_header(self.out)
        rd = self.out[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]]
        entries, tail = pb.cpio_decode(pb.decompress(rd, "gzip"))
        entries = mutate([[m, list(f), n, d] for m, f, n, d in entries])
        new = pb.compress(b"".join(pb.cpio_entry(m, f, n, d) for m, f, n, d in entries) + tail, "gzip")
        head = bytearray(self.out[:pb.PAGE])
        struct.pack_into("<I", head, 12, len(new))
        kern = self.out[pb.PAGE:h["ramdisk_off"]]
        body = bytes(head) + kern + new
        return body + b"\0" * (len(self.out) - len(body))

    def rejected(self, out):
        with self.assertRaises(pb.PatchError):
            pb.verify(self.img, out, WRAPPER, len(self.out))

    def test_accepts_the_real_output(self):
        pb.verify(self.img, self.out, WRAPPER, len(self.out))

    def test_rejects_non_executable_wrapper(self):
        def m(e):
            for x in e:
                if pb.norm(x[2]) == b"init": x[1][1] = 0o100644
            return e
        self.rejected(self.rebuild(m))

    def test_rejects_changed_uid(self):
        def m(e):
            e[2][1][2] = 1000
            return e
        self.rejected(self.rebuild(m))

    def test_rejects_reordered_entries(self):
        self.rejected(self.rebuild(lambda e: e[:-1][::-1] + e[-1:]))

    def test_rejects_garbage_after_ramdisk(self):
        out = bytearray(self.out)
        out[-10] = 0xFF
        self.rejected(bytes(out))


class Refusals(unittest.TestCase):
    def assertRefused(self, img, wrapper=WRAPPER, size=None, text=""):
        with self.assertRaises(pb.PatchError) as cm:
            pb.patch(img, wrapper, size)
        self.assertIn(text, str(cm.exception))

    def test_already_patched(self):
        a = ARCHIVE + [("init.real", 0o100750, STOCK_INIT)]
        self.assertRefused(boot_image(pb.compress(cpio(a), "gzip")), text="already")

    def test_magisk_ramdisk(self):
        a = ARCHIVE + [(".backup", 0o040755, b""), (".backup/init", 0o100750, STOCK_INIT)]
        self.assertRefused(boot_image(pb.compress(cpio(a), "gzip")), text="root tool")

    def test_no_init(self):
        self.assertRefused(boot_image(pb.compress(cpio(ARCHIVE[1:]), "gzip")), text="exactly one init")

    def test_init_symlink(self):
        a = [("init", 0o120777, b"/system/bin/init")] + ARCHIVE[1:]
        self.assertRefused(boot_image(pb.compress(cpio(a), "gzip")), text="regular file")

    def test_old_header(self):
        self.assertRefused(boot_image(pb.compress(cpio(ARCHIVE), "gzip"), version=2), text="version 2")

    def test_signature(self):
        self.assertRefused(boot_image(pb.compress(cpio(ARCHIVE), "gzip"), signature=4096), text="signature")

    def test_not_boot(self):
        self.assertRefused(b"\0" * 8192, text="magic")

    def test_not_elf(self):
        self.assertRefused(boot_image(pb.compress(cpio(ARCHIVE), "gzip")), wrapper=b"#!/bin/sh", text="ELF")

    def test_grows_past_unpadded_input(self):
        img = boot_image(pb.compress(cpio(ARCHIVE), "gzip"))
        self.assertRefused(img, wrapper=WRAPPER * 2000, text="does not fit")

    def test_blocks_line_after_trailer_is_kept(self):
        raw = cpio(ARCHIVE) + b"6626 blocks\n" + b"\0" * 20
        img = boot_image(pb.compress(raw, "gzip"), pad_to=1024 * 1024)
        out, _ = pb.patch(img, WRAPPER, None)
        pb.verify(img, out, WRAPPER, len(out))
        h = pb.parse_header(out)
        new = pb.decompress(out[h["ramdisk_off"]:h["ramdisk_off"] + h["ramdisk_size"]], "gzip")
        self.assertTrue(new.endswith(b"6626 blocks\n" + b"\0" * 20))

    def test_second_archive(self):
        rd = pb.compress(cpio(ARCHIVE) + cpio([("init", 0o100750, b"x")]), "gzip")
        self.assertRefused(boot_image(rd), text="more than one cpio archive")

    def test_bad_hex_field(self):
        raw = bytearray(cpio(ARCHIVE))
        raw[6:14] = b" +0x1f  "
        self.assertRefused(boot_image(pb.compress(bytes(raw), "gzip")), text="field")

    def test_does_not_fit(self):
        img = boot_image(pb.compress(cpio(ARCHIVE), "gzip"))
        self.assertRefused(img, size=pb.PAGE * 2, text="does not fit")

    def test_unknown_compression(self):
        self.assertRefused(boot_image(b"XZ??" + b"\0" * 100), text="compression")


class Cli(unittest.TestCase):
    def test_cli_writes_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "boot.img").write_bytes(boot_image(pb.compress(cpio(ARCHIVE), "gzip")))
            (d / "init").write_bytes(WRAPPER)
            tool = str(ROOT / "tools" / "patch-boot.py")
            ok = subprocess.run([sys.executable, tool, "--boot", str(d / "boot.img"),
                                 "--wrapper", str(d / "init"), "--output", str(d / "out.img")],
                                capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("verified", ok.stdout)
            same = subprocess.run([sys.executable, tool, "--boot", str(d / "boot.img"),
                                   "--wrapper", str(d / "init"), "--output", str(d / "boot.img")],
                                  capture_output=True, text=True)
            self.assertEqual(same.returncode, 2)


if __name__ == "__main__":
    unittest.main()
