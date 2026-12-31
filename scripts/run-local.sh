#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# R17 local product entry: build the current worktree and launch either the
# real GUI (default) or the unified CLI (--cli ...).  No root, no install,
# no system configuration changes.
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

build_cli() {
    mkdir -p build
    cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic -I native \
        native/memreduct_cli.c native/product_clean.c native/balance_exec.c \
        native/anon_reclaim.c native/balance_reclaim.c native/balance_policy.c \
        -o build/memreduct-cli
}

if [[ "${1:-}" == "--cli" ]]; then
    shift
    command -v cc >/dev/null 2>&1 || { echo "run-local: cc is required" >&2; exit 1; }
    build_cli
    exec ./build/memreduct-cli "$@"
fi

command -v cc >/dev/null 2>&1 || { echo "run-local: cc is required" >&2; exit 1; }
[[ -x scripts/zam-build.sh ]] || { echo "run-local: scripts/zam-build.sh is missing" >&2; exit 1; }
if pgrep -f 'memreduct_zamak-' >/dev/null 2>&1; then
    echo "run-local: a Mem Reduct GUI instance is already running; close it before launching a new build" >&2
    pgrep -af 'memreduct_zamak-' >&2 || true
    exit 1
fi

scripts/zam-build.sh "$root" >/tmp/memreduct-r17-build.log 2>&1 || {
    tail -80 /tmp/memreduct-r17-build.log >&2
    exit 1
}
bin="$(sed -n 's/^OUTPUT //p' /tmp/memreduct-r17-build.log | tail -n 1)"
[[ -n "$bin" && -x "$bin" ]] || { echo "run-local: no GUI binary produced" >&2; exit 1; }
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-1}"
export DISPLAY="${DISPLAY:-:0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
echo "run-local: launching $bin" >&2
exec "$bin" "$@"
