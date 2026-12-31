#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# R17 local read-only check, optionally followed by one real product clean.
# Usage: scripts/check-local-memory.sh [--clean] [--mode quick|smart|deep]
#        [--target SIZE] [--settle SECONDS] [--json]
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"
mkdir -p build
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic -I native \
    native/memreduct_cli.c native/product_clean.c native/balance_exec.c \
    native/anon_reclaim.c native/balance_reclaim.c native/balance_policy.c \
    -o build/memreduct-cli

clean=0
args=()
for arg in "$@"; do
    if [[ "$arg" == "--clean" ]]; then clean=1; else args+=("$arg"); fi
done

if [[ $clean -eq 0 ]]; then
    exec ./build/memreduct-cli --status "${args[@]}"
fi

echo "=== before ==="
./build/memreduct-cli --status
./build/memreduct-cli --clean "${args[@]}"
echo "=== after ==="
./build/memreduct-cli --status
