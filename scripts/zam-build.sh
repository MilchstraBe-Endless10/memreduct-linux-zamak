#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# scripts/zam-build.sh — content-addressed pre-build gate around `zam build`.
#
# ─── HONEST LABELING: THIS IS A WORKAROUND, NOT A FIX ────────────────────────
# zam 0.2.0's native object cache keys each translation unit by the content of
# the .c file listed in zam.toml [native] sources. It does NOT track
# transitive #include changes: editing a header, or a .c file that is only
# reachable through another .c's #include (native/gui_window.c via
# native/gui_window_ci.c), still yields OBJECT HIT and links stale code — up to
# a hard "undefined reference" link failure. Minimal reproduction:
# tests/fixtures/zam-cache-repro/. Upstream report text:
# docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md.
#
# The shipped compiler is a closed-source npm binary
# (zamak-linux-x64/bin/zam), so the cache key itself cannot be fixed from this
# project. This script therefore adds a project-level correctness gate:
#
#   1. Compute one aggregate fingerprint over the FULL transitive #include
#      closure of every [native] sources entry (via `cc -MM`, which — unlike
#      zam 0.2.0 — does follow #include "..." into .c and .h files), plus the
#      sources list itself and the zam version.
#   2. If the fingerprint matches the last SUCCESSFUL build record and the
#      expected output binary is still present, reuse it (cache hits are safe
#      here: no transitively-included file changed).
#   3. Otherwise rebuild with a FRESH ZAMAK_CACHE_DIR, so zam's per-object
#      cache cannot serve any stale unit, then record the new fingerprint.
#
# Correctness argument: zam's cache is only ever wrong when a transitive
# include changed while no top-level source did — and any such change produces
# a new fingerprint, which discards the cache wholesale. When the fingerprint
# is unchanged, zam's own HITs are equivalent to a full rebuild.
#
# Usage: scripts/zam-build.sh [project-dir]   (default: this repo's root)
# Requires: zam, cc, sha256sum. Never needs root and never touches anything
# outside <project-dir>/build/. This script replaces no memory-reclaim logic:
# it only decides when the GUI binary must be recompiled.
set -euo pipefail

project_dir="${1:-}"
if [[ -z "$project_dir" ]]; then
    project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fi
project_dir="$(cd "$project_dir" && pwd)"
cd "$project_dir"

for cmd in zam cc sha256sum sed; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "zam-build: missing command: $cmd" >&2; exit 1; }
done

[[ -f zam.toml ]] || { echo "zam-build: $project_dir/zam.toml not found" >&2; exit 1; }

project_name="$(sed -n 's/^[[:space:]]*name[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' zam.toml | head -1)"
[[ -n "$project_name" ]] || { echo "zam-build: cannot read project name from zam.toml" >&2; exit 1; }

build_dir="$project_dir/build"
state_file="$build_dir/.zam-native-fingerprint"
cache_dir="$build_dir/.zam-fresh-cache"

# ── Parse the [native] sources list ─────────────────────────────────────────
# Handles the single-line `sources = ["a.c", "b.c"]` form used by zam.toml
# (the zam format itself keeps arrays on one line).
sources_line="$(sed -n '/^\[native\]/,/^\[/ { /^[[:space:]]*sources[[:space:]]*=/p; }' zam.toml)"
if [[ -z "$sources_line" ]]; then
    # No native sources: nothing the cache bug can corrupt; pass straight through.
    exec zam build .
fi
mapfile -t native_sources < <(
    printf '%s' "$sources_line" | sed 's/^[^[]*\[//; s/\].*$//' | tr ',' '\n' \
        | sed 's/^[[:space:]]*//; s/[[:space:]]*$//; s/^"//; s/"$//' | grep -v '^$' || true
)
if [[ ${#native_sources[@]} -eq 0 || -z "${native_sources[0]}" ]]; then
    echo "zam-build: [native] sources list in zam.toml is empty or unparsable" >&2
    exit 1
fi

for src in "${native_sources[@]}"; do
    [[ -f "$src" ]] || { echo "zam-build: listed source '$src' does not exist" >&2; exit 1; }
done

# ── Transitive #include closure per source (cc -MM follows #include "x.c") ──
# -MM omits system headers, which is what we want: they are outside this
# project and, unlike the real bug, never change mid-development.
declare -a closure_files=()
seen_file() {
    local f="$1"
    local existing
    for existing in "${closure_files[@]:-}"; do
        [[ "$existing" == "$f" ]] && return 0
    done
    return 1
}
for src in "${native_sources[@]}"; do
    deps="$(cc -MM "$src" 2>/dev/null)" || {
        echo "zam-build: cc -MM failed for '$src' (preprocessor error?)" >&2
        exit 1
    }
    # Shape: "target: dep dep dep" (one line, since we run one file at a time).
    deps="${deps#*:}"
    for dep in $deps; do
        [[ -f "$dep" ]] || continue
        closure_files+=("$dep")
    done
done
[[ ${#closure_files[@]} -gt 0 ]] || { echo "zam-build: empty include closure" >&2; exit 1; }

# ── Aggregate fingerprint ────────────────────────────────────────────────────
fingerprint_input="$(
    {
        printf 'zam-version=%s\n' "$(zam --version 2>/dev/null || echo unknown)"
        printf 'sources=%s\n' "$sources_line"
        printf '%s\n' "${closure_files[@]}" | sort -u | while read -r f; do
            printf '%s  %s\n' "$(sha256sum "$f" | cut -d' ' -f1)" "$f"
        done
    } | sha256sum | cut -d' ' -f1
)"

last_fp=""
if [[ -f "$state_file" ]]; then
    last_fp="$(sed -n '1s/^fingerprint=\([0-9a-f]*\)$/\1/p' "$state_file")"
fi

expected_output_glob="$build_dir/${project_name}-"*''
output_present=false
if compgen -G "$expected_output_glob" >/dev/null; then
    output_present=true
fi

if [[ -n "$last_fp" && "$last_fp" == "$fingerprint_input" ]] && $output_present; then
    echo "zam-build: native include closure unchanged (fingerprint ${fingerprint_input:0:16}…) — reusing existing build output"
    compgen -G "$expected_output_glob" >/dev/null && ls -t "$build_dir/${project_name}-"* | head -1
    exit 0
fi

# ── Full rebuild with a fresh zam object cache ──────────────────────────────
mkdir -p "$build_dir"
# Stale same-named outputs in build/ can trigger zam 0.2.0's separate
# "corrupt cache entry" error; the fresh link key after a rebuild uses a new
# name anyway, so removing only this project's old GUI outputs is safe. The
# helper binaries produced by scripts/build-arch.sh are left alone.
rm -f "$build_dir/${project_name}-"*
rm -rf "$cache_dir"

echo "zam-build: include closure changed (fingerprint ${last_fp:-none} -> ${fingerprint_input:0:16}…) — rebuilding with fresh ZAMAK_CACHE_DIR"
if ! ZAMAK_CACHE_DIR="$cache_dir" zam build .; then
    echo "zam-build: zam build failed; not recording fingerprint" >&2
    exit 1
fi

new_output="$(ls -t "$build_dir/${project_name}-"* 2>/dev/null | head -1 || true)"
{
    echo "fingerprint=$fingerprint_input"
    echo "output=$new_output"
    echo "generated_by=scripts/zam-build.sh"
} >"$state_file"
echo "zam-build: OK — output $new_output (fingerprint ${fingerprint_input:0:16}… recorded)"
