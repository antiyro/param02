#!/bin/sh
# Builds the boot wrapper as a static aarch64 Linux binary: out/init.
#   ./build.sh [PARAM_SECTORS]   (default 20480 = 10 MiB, see bin/known-devices.txt)
# Uses zig if present, else the Android NDK clang ($ANDROID_NDK_HOME).
# SPDX-License-Identifier: GPL-3.0-or-later
set -eu
cd "$(dirname "$0")"
sectors=${1:-20480}
case "$sectors" in ''|*[!0-9]*) echo "PARAM_SECTORS must be a number" >&2; exit 1 ;; esac

flags="-std=c11 -Os -Wall -Wextra -Werror -static -DPARAM_SECTORS=$sectors"
src="wrapper/main.c wrapper/rearm.c"
mkdir -p out
if command -v zig >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  zig cc -target aarch64-linux-musl $flags -s -o out/init $src
elif [ -n "${ANDROID_NDK_HOME:-}" ]; then
  bin=$(echo "$ANDROID_NDK_HOME"/toolchains/llvm/prebuilt/*/bin)
  # shellcheck disable=SC2086
  "$bin/clang" --target=aarch64-linux-android30 $flags -o out/init $src
  "$bin/llvm-strip" --strip-all out/init
else
  echo "need zig or ANDROID_NDK_HOME" >&2
  exit 1
fi

# Refuse anything that is not a static aarch64 executable.
python3 - out/init <<'PY'
import struct, sys
b = open(sys.argv[1], "rb").read()
assert b[:4] == b"\x7fELF" and b[4] == 2 and b[5] == 1, "not a 64-bit LE ELF"
e_type, e_machine = struct.unpack_from("<HH", b, 16)
assert e_machine == 183, "not aarch64"
phoff, = struct.unpack_from("<Q", b, 32)
phentsize, phnum = struct.unpack_from("<HH", b, 54)
types = [struct.unpack_from("<I", b, phoff + i * phentsize)[0] for i in range(phnum)]
assert 3 not in types and 2 not in types, "dynamic binary (PT_INTERP or PT_DYNAMIC)"
PY

if command -v sha256sum >/dev/null 2>&1; then sum=$(sha256sum out/init); else sum=$(shasum -a 256 out/init); fi
echo "out/init  PARAM_SECTORS=$sectors  $(wc -c < out/init | tr -d ' ') bytes"
echo "$sum"
