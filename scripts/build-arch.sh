#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
for cmd in zam cc pkg-config; do
    command -v "$cmd" >/dev/null || { echo "Missing command: $cmd" >&2; exit 1; }
done
pkg-config --exists gtk+-3.0 || { echo 'Missing GTK 3 development files (Arch: sudo pacman -S gtk3 pkgconf)' >&2; exit 1; }
echo 'Checking Zamak modules'
zam check .
echo 'Running Zamak tests'
zam test .
echo 'Building native GUI'
# Unified build gate: fingerprints transitive includes/compiler/manifest and
# selectively invalidates zam's native object cache. Never skips zam build.
bash scripts/zam-build.sh .
mkdir -p build
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic \
   -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
   -o build/memreduct-zamak-helper native/memreduct_helper.c
# The cross-process helper is a separate binary with a separate Polkit action.
# It is never linked into the GUI, never installed over the page-cache helper,
# and never built with MEMREDUCT_TESTING here.
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic \
   -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
   -o build/memreduct-zamak-crossproc-helper native/crossproc_helper.c
# Q18-C workingset helper: a separate privileged binary for anonymous-page
# reclaim. Same discipline: fixed argv, one request per process, no test
# hooks. The installer and the GUI preflight scan this binary for the exact
# MR_WORKINGSET_PROTOCOL_ABI marker before staging or launching it.
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic \
   -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
   -o build/memreduct-zamak-workingset-helper \
   native/workingset_main.c native/workingset_helper.c
echo 'Build successful. Run: sudo bash scripts/install-arch.sh'
