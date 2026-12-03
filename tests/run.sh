#!/bin/sh
# Offline tests for bin/paramctl against a fake param image.
# Usage: tests/run.sh [shell]   (default: sh; CI also runs dash and bash)
# SPDX-License-Identifier: GPL-3.0-or-later

# A && ok || bad is intended: bad must also run when the check fails.
# shellcheck disable=SC2015,SC2012

set -u
SH=${1:-sh}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
TOOL="$ROOT/bin/paramctl"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

pass=0 fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); printf 'FAIL: %s\n' "$*"; }

SIZE=10485760
KNOWN="$WORK/known.txt"
echo "TESTBL001 $SIZE SM-TEST test device" > "$KNOWN"

# make_image SELECTOR_HEX DEBUG_ASCII UPLOAD_HEX
make_image() {
  img="$WORK/param.img"
  dd if=/dev/zero of="$img" bs=1048576 count=10 2>/dev/null
  # shellcheck disable=SC2059
  printf "\\$(printf '%03o' "0x$1")" | dd of="$img" bs=1 seek=0 conv=notrunc 2>/dev/null
  printf '%s' "$2" | dd of="$img" bs=1 seek=9437184 conv=notrunc 2>/dev/null
  [ "$(dd if="$img" bs=4096 skip=2304 count=1 2>/dev/null | head -c 4)" = "$2" ] || echo "make_image: debug write failed" >&2
  # shellcheck disable=SC2059
  printf "\\$(printf '%03o' "0x$3")" | dd of="$img" bs=1 seek=9438196 conv=notrunc 2>/dev/null
}

run() {
  TWRPFIRST_TEST=1 TWRPFIRST_PARAM_DEV="$WORK/param.img" \
  TWRPFIRST_BOOTLOADER="${BL-TESTBL001}" TWRPFIRST_KNOWN="$KNOWN" \
  TWRPFIRST_LOCKDIR="$WORK/lock" "$SH" "$TOOL" "$@"
}

byte0() { dd if="$WORK/param.img" bs=1 count=1 2>/dev/null | od -An -tx1 | tr -d ' \n'; }
sum()   { cksum < "$WORK/param.img"; }

# Everything except byte 0 must stay identical after arm/disarm.
rest_sum() { tail -c +2 "$WORK/param.img" | cksum; }

# 1. arm 00 -> 02, only byte 0 changes
make_image 00 DLOW 00
before=$(rest_sum)
run --quiet arm && [ "$(byte0)" = 02 ] && ok || bad "arm 00->02"
[ "$(rest_sum)" = "$before" ] && ok || bad "arm touched bytes other than 0"
[ "$(wc -c < "$WORK/param.img" | tr -d ' ')" = "$SIZE" ] && ok || bad "arm changed the size"

# 2. arm is idempotent
run --quiet arm && [ "$(byte0)" = 02 ] && ok || bad "arm 02->02"

# 3. disarm 02 -> 00
run --quiet disarm && [ "$(byte0)" = 00 ] && ok || bad "disarm 02->00"
[ "$(rest_sum)" = "$before" ] && ok || bad "disarm touched bytes other than 0"

# 4. unknown selector value: fail closed, nothing written
make_image 07 DLOW 00
s=$(sum)
run --quiet arm 2>/dev/null; rc=$?
[ "$rc" = 3 ] && ok || bad "unknown selector should exit 3, got $rc"
[ "$(sum)" = "$s" ] && ok || bad "unknown selector: image was modified"

# 5. unlisted bootloader: refuse without --force
make_image 00 DLOW 00
(BL=OTHERBL run --quiet arm 2>/dev/null); rc=$?
[ "$rc" = 2 ] && ok || bad "unlisted bootloader should exit 2, got $rc"
[ "$(byte0)" = 00 ] && ok || bad "unlisted bootloader: byte 0 was written"

# 6. --force skips the list but still arms only from 00
(BL=OTHERBL run --quiet --force arm 2>/dev/null) && [ "$(byte0)" = 02 ] && ok || bad "--force arm"
make_image 07 DLOW 00
(BL=OTHERBL run --quiet --force arm 2>/dev/null); rc=$?
[ "$rc" = 3 ] && ok || bad "--force must still fail closed on unknown value, got $rc"

# 6b. --force never overrides the size of a listed bootloader
dd if=/dev/zero of="$WORK/param.img" bs=1048576 count=4 2>/dev/null
run --quiet --force arm 2>/dev/null; rc=$?
[ "$rc" = 2 ] && ok || bad "--force on a listed bootloader with a wrong size should exit 2, got $rc"

# 6c. options after the command are refused, not ignored
make_image 00 DLOW 00
run arm --force 2>/dev/null; rc=$?
[ "$rc" = 1 ] && [ "$(byte0)" = 00 ] && ok || bad "arm --force should exit 1 and write nothing, got $rc"

# 7. wrong partition size: refuse
dd if=/dev/zero of="$WORK/param.img" bs=1048576 count=4 2>/dev/null
run --quiet arm 2>/dev/null; rc=$?
[ "$rc" = 2 ] && ok || bad "wrong size should exit 2, got $rc"

# 8. warnings on debug_level / force_upload, never written
make_image 00 DMID 05
out=$(run --quiet arm 2>&1)
case "$out" in *"debug_level is DMID"*) ok ;; *) bad "no debug_level warning" ;; esac
case "$out" in *"force_upload is on"*) ok ;; *) bad "no force_upload warning" ;; esac
lvl=$(dd if="$WORK/param.img" bs=4096 skip=2304 count=1 2>/dev/null | head -c 4)
[ "$lvl" = DMID ] && ok || bad "debug_level was modified"

# 9. status and check
make_image 02 DLOW 00
run status | grep -q "selector:     02 (armed" && ok || bad "status selector line"
run --quiet check && ok || bad "check on listed device"
(BL='' run --quiet check); rc=$?
[ "$rc" = 2 ] && ok || bad "check without bootloader should exit 2, got $rc"

# 10. backup matches the image
run --quiet backup "$WORK/bk" >/dev/null && ok || bad "backup failed"
f=$(ls "$WORK"/bk/param-*.img 2>/dev/null | head -n1)
[ -n "$f" ] && cmp -s "$f" "$WORK/param.img" && ok || bad "backup differs"
[ -s "$f.sha256" ] && ok || bad "backup sha256 file missing"

# 11. a held lock makes arm give up instead of writing
make_image 00 DLOW 00
mkdir "$WORK/lock"
run --quiet arm 2>/dev/null; rc=$?
rmdir "$WORK/lock"
[ "$rc" = 6 ] && ok || bad "held lock should exit 6, got $rc"
[ "$(byte0)" = 00 ] && ok || bad "held lock: byte 0 was written"

# 12. a wrong staged byte aborts before param is touched
make_image 00 DLOW 00
s=$(sum)
(TWRPFIRST_TEST_CORRUPT_STAGE=1 run --quiet arm 2>/dev/null); rc=$?
[ "$rc" = 4 ] && ok || bad "corrupt staged byte should exit 4, got $rc"
[ "$(sum)" = "$s" ] && ok || bad "corrupt staged byte: image was modified"
[ ! -d "$WORK/lock" ] && ok || bad "lock not released after abort"

# 13. lock is released after a run
run --quiet arm && [ ! -d "$WORK/lock" ] && ok || bad "lock not released"

printf '%s: %d passed, %d failed\n' "$SH" "$pass" "$fail"
[ "$fail" = 0 ]
