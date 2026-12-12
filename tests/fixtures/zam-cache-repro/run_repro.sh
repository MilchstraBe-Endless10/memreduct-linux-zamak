#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Evidence script for the zam 0.2.0 native object-cache defect (PR #24).
#
# Runs the fixture in tests/fixtures/zam-cache-repro/ from an isolated temp
# copy so the fixture itself stays pristine, and demonstrates both observed
# failure modes without ever touching real memory or privileged paths:
#
#   Stage 1 — silent staleness: native/b.c is changed while native/a.c (the
#             only file listing it, via #include) is untouched. zam reports
#             OBJECT HIT for a.c and links the OLD b.c behaviour.
#   Stage 2 — undefined reference: b.c renames a function and a second unit
#             (c.c) is updated to call the new name. a.c's stale cached object
#             still contains the old name and the link fails.
#
# Usage: bash tests/fixtures/zam-cache-repro/run_repro.sh [workdir]
# Requires: zam (0.2.0), cc. Never needs root, GTK, or network.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
work="${1:-$(mktemp -d /tmp/zam-cache-repro.XXXXXX)}"

command -v zam >/dev/null 2>&1 || { echo "repro: zam not on PATH (SKIP)" >&2; exit 0; }
command -v cc >/dev/null 2>&1 || { echo "repro: cc not on PATH (SKIP)" >&2; exit 0; }

rm -rf "$work"
mkdir -p "$work"
cp -r "$here"/. "$work"/
cd "$work"
export ZAMAK_CACHE_DIR="$work/.zamcache"
rm -rf build "$ZAMAK_CACHE_DIR"

fail=0

echo "== stage 0: baseline build =="
zam build . 2>&1 | tee "$work/stage0.log"
stage0_out="$(ls -t build/zam_cache_repro-* | head -1)"
echo "baseline binary: $stage0_out"

echo
echo "== stage 1: change b.c only (f returns 2); a.c untouched =="
cat > native/b.c <<'EOF'
#include <stdint.h>

int64_t f(void) { return 2; }
EOF
if zam build . 2>&1 | tee "$work/stage1.log"; then
    out1="$(ls -t build/zam_cache_repro-* | head -1)"
    got="$("$out1" 2>&1 | head -1 || true)"
    if grep -q "OBJECT HIT.*native/a.c" "$work/stage1.log" && [ "$got" = "1" ]; then
        echo "STAGE 1 REPRODUCED: OBJECT HIT reused stale a.c object; binary still prints '1' (expected '2')"
    else
        echo "stage 1: zam behaved correctly (stale object NOT reused; output=$got)"
        fail=1
    fi
else
    echo "stage 1: build failed unexpectedly"; fail=1
fi

echo
echo "== stage 2: rename g->h in b.c, update c.c to call h; a.c untouched =="
cat > native/b.c <<'EOF'
#include <stdint.h>

int64_t f(void) { return 2; }
int64_t h(void) { return 3; }
EOF
cat > native/c.c <<'EOF'
#include <stdint.h>

int64_t h(void);

int64_t mr_repro_c(void) { return h(); }
EOF
if zam build . 2>&1 | tee "$work/stage2.log"; then
    echo "stage 2: zam behaved correctly (link succeeded after transitive include change)"
    fail=1
else
    if grep -q "OBJECT HIT.*native/a.c" "$work/stage2.log" \
        && grep -q "undefined reference" "$work/stage2.log"; then
        echo "STAGE 2 REPRODUCED: stale a.c object + undefined reference at link"
    else
        echo "stage 2: failed for an unexpected reason:"; fail=1
    fi
fi

echo
echo "Workdir with logs kept for inspection: $work"
exit "$fail"
