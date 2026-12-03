# SPDX-License-Identifier: GPL-3.0-or-later
# Runs inside the VM (tests/vm/run.py) against the real param block device.
# Checks are eval-ed strings, so shellcheck cannot follow them.
# shellcheck disable=SC2329,SC2046,SC2086,SC2059,SC2034
# paramctl on a real block device, under the shell/applets in PATH.
P=/pc/paramctl
DEV=/dev/block/by-name/param
fail=0
t() { if eval "$2"; then echo "PC: ok   $1"; else echo "PC: FAIL $1"; fail=1; fi; }
b0() { printf '%s' $(dd if=$DEV bs=1 count=1 2>/dev/null | od -An -tx1); }
setb() { printf "$1" | dd of=$DEV bs=1 seek=0 count=1 conv=notrunc 2>/dev/null; }
setb '\000'
sh $P status | sed 's/^/PC:   /'
t "status says supported" "sh $P status 2>/dev/null | grep -q 'supported:    yes'"
t "arm 00 -> 02" "sh $P --quiet arm && [ \"\$(b0)\" = 02 ]"
t "arm again is a no-op" "sh $P --quiet arm && [ \"\$(b0)\" = 02 ]"
t "disarm 02 -> 00" "sh $P --quiet disarm && [ \"\$(b0)\" = 00 ]"
t "bytes 1-8 untouched" "[ \"\$(dd if=$DEV bs=1 skip=1 count=8 2>/dev/null)\" = UNTOUCH! ]"
t "lock released" "[ ! -e /dev/.paramctl.lock ]"
setb '\007'
sh $P --quiet arm 2>/dev/null; rc=$?
t "unknown value 07: exit 3, untouched" "[ $rc = 3 ] && [ \"\$(b0)\" = 07 ]"
setb '\000'
FAKE_BL=OTHER sh $P --quiet arm 2>/dev/null; rc=$?
t "unlisted bootloader: exit 2, untouched" "[ $rc = 2 ] && [ \"\$(b0)\" = 00 ]"
mkdir /dev/.paramctl.lock
sh $P --quiet arm 2>/dev/null; rc=$?
rmdir /dev/.paramctl.lock
t "held lock: exit 6, untouched" "[ $rc = 6 ] && [ \"\$(b0)\" = 00 ]"
printf 'DMID' | dd of=$DEV bs=1 seek=9437184 conv=notrunc 2>/dev/null
out=$(sh $P --quiet arm 2>&1)
t "DMID warning shown, arm still done" "echo \"\$out\" | grep -q 'debug_level is DMID' && [ \"\$(b0)\" = 02 ]"
t "debug_level not rewritten" "[ \"\$(dd if=$DEV bs=4096 skip=2304 count=1 2>/dev/null | head -c 4)\" = DMID ]"
mkdir -p /tmp
t "backup matches the partition" "f=\$(sh $P --quiet backup /tmp/bk) && cmp -s \"\$f\" $DEV && [ -s \"\$f.sha256\" ]"
echo "PC-RESULT $([ $fail = 0 ] && echo PASS || echo FAIL)"
exit $fail
