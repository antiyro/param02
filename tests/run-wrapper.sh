#!/bin/sh
# Host tests for the boot wrapper: the pure logic, then the real main.c built
# for the host with /init.real replaced by a probe.
# SPDX-License-Identifier: GPL-3.0-or-later
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
CC=${CC:-cc}
CFLAGS="-std=c11 -Wall -Wextra -Werror -O2"
fail=0

# shellcheck disable=SC2086
$CC $CFLAGS -o "$WORK/test_rearm" "$ROOT/tests/test_rearm.c" "$ROOT/wrapper/rearm.c"
"$WORK/test_rearm" "$WORK" || fail=1

# The probe stands in for /init.real and prints the argv it received.
printf '#!/bin/sh\nprintf "%%s|" "$@"\n' > "$WORK/probe"
chmod +x "$WORK/probe"
# shellcheck disable=SC2086
$CC $CFLAGS -DREAL_INIT="\"$WORK/probe\"" -o "$WORK/init" \
    "$ROOT/wrapper/main.c" "$ROOT/wrapper/rearm.c"

out=$("$WORK/init" bootconfig nohyp_uart)
[ "$out" = "bootconfig|nohyp_uart|" ] || { echo "FAIL: argv not passed through: $out"; fail=1; }

printf '\000rest' > "$WORK/p.bin"
out=$("$WORK/init" --selftest "$WORK/p.bin")
[ "$out" = "selftest: armed-00-to-02" ] || { echo "FAIL: selftest output: $out"; fail=1; }
[ "$(od -An -tx1 -N1 "$WORK/p.bin" | tr -d ' ')" = 02 ] || { echo "FAIL: selftest did not arm"; fail=1; }

# Missing real init: must exit 127, never anything else.
# shellcheck disable=SC2086
$CC $CFLAGS -DREAL_INIT="\"$WORK/missing\"" -o "$WORK/init-missing" \
    "$ROOT/wrapper/main.c" "$ROOT/wrapper/rearm.c"
set +e; "$WORK/init-missing"; rc=$?; set -e
[ "$rc" = 127 ] || { echo "FAIL: missing real init should exit 127, got $rc"; fail=1; }

[ "$fail" = 0 ] && echo "wrapper host tests: ok"
exit "$fail"
