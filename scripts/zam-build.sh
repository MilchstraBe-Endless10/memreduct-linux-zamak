#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# scripts/zam-build.sh — the project's unified, cache-correct build entry.
#
# ─── WHY THIS EXISTS ─────────────────────────────────────────────────────────
# zam 0.2.0's native object cache keys each translation unit by the content of
# the .c file listed in zam.toml [native] sources. It does NOT track
# transitive #include changes: editing a header, or a .c file that is only
# reachable through another .c's #include (native/gui_window.c via
# native/gui_window_ci.c), still yields OBJECT HIT and links stale code — up
# to a hard "undefined reference" link failure. Minimal reproduction:
# tests/fixtures/zam-cache-repro/. Upstream report text:
# docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md. The compiler is a closed-source npm
# binary, so the cache key itself cannot be fixed from this project
# (docs/D2B-ZAMAK-TOOLCHAIN.md records the investigation).
#
# ─── WHAT THIS SCRIPT DOES ───────────────────────────────────────────────────
# Every invocation runs `zam build .` (this script NEVER skips the build:
# .zm business code must be recompiled even when no C file changed). Around
# that it adds a correctness gate for the native object cache:
#
#   1. Parse [native] sources from zam.toml (TOML-safe parsing via python3;
#      no naive shell word splitting on paths).
#   2. Scan the transitive #include closure of every source with the SAME
#      effective include arguments zam 0.2.0 uses when compiling (each
#      source's directory, the vendored libui-ng headers, and the GTK3
#      pkg-config cflags — observed with strace; see docs/D2B-ZAMAK-TOOLCHAIN.md).
#   3. Compute a fingerprint over: the sources list, every file in the
#      transitive closure, the effective include arguments, the compiler
#      identity (path/version/target), the zam version, and the whole
#      zam.toml (any manifest change can affect the build).
#   4. If the fingerprint is unchanged from the last successful build AND the
#      recorded output still exists, is executable, and still hashes to the
#      recorded SHA-256, zam's own cache hits are safe: run `zam build .` and
#      keep the recorded state.
#   5. If anything native changed, delete from the cache EXACTLY the objects
#      zam could serve stale — the objects keyed to our [native] sources
#      (mapped via the previous build's OBJECT log) — plus the cached link
#      results (.exe*). Vendored libui objects survive, so a rebuild costs
#      ~1 s of object time instead of ~25 s of vendored-library compilation.
#      .zmo module objects are content-keyed by zam and always stay valid.
#   6. Verify the produced binary (exists, executable, hash recorded) and
#      only then atomically update the state file (tmp + rename). A failed
#      build never records success; the previous good binary is restored.
#
# Concurrency: all state and cache mutations happen under flock on a lock
# file, so two builders cannot race the cache or the state file.
#
# Usage: scripts/zam-build.sh [project-dir]   (default: this repo's root)
# Requires: zam, cc, python3, pkg-config, sha256sum, flock, awk.
# Never needs root and never touches anything outside <project-dir>/build/
# and the ZAMAK_CACHE_DIR it manages. This script replaces no memory-reclaim
# logic: it only decides how the project's binary is (re)compiled.
set -euo pipefail

project_dir="${1:-}"
if [[ -z "$project_dir" ]]; then
    project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fi
project_dir="$(cd "$project_dir" && pwd)"
cd "$project_dir"

for cmd in zam cc python3 pkg-config sha256sum flock awk sed; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "zam-build: missing command: $cmd" >&2; exit 1; }
done

[[ -f zam.toml ]] || { echo "zam-build: $project_dir/zam.toml not found" >&2; exit 1; }

build_dir="$project_dir/build"
mkdir -p "$build_dir"
lock_file="$build_dir/.zam-build.lock"
state_file="$build_dir/.zam-build-state"
last_log="$build_dir/.zam-build-last.log"
# key→source map mined from the last SUCCESSFUL build; a failed build must
# never overwrite it (the mapping is what makes selective invalidation work).
keymap_file="$build_dir/.zam-cache-keymap"

exec 9>"$lock_file"
flock 9   # serialize state/cache mutation across concurrent builders

# ── Parse zam.toml (python3; handles quoting/escapes without shell splitting) ──
parse_out="$(python3 - <<'PY'
import re
try:
    import tomllib
    with open("zam.toml", "rb") as fh:
        data = tomllib.load(fh)
    name = data.get("project", {}).get("name", "")
    native = data.get("native", {}).get("sources", []) or []
except ModuleNotFoundError:
    name, native = "", []
    section = None
    for line in open("zam.toml", encoding="utf-8"):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]; continue
        if section == "project" and "=" in s:
            k, _, v = s.partition("=")
            if k.strip() == "name":
                name = v.strip().strip('"').strip("'")
        if section == "native" and "=" in s:
            k, _, v = s.partition("=")
            if k.strip() == "sources":
                am = re.search(r"\[(.*?)\]", v, re.S)
                if am:
                    native = re.findall(r'"([^"]*)"', am.group(1))
print(name)
print("NATIVE=" + "\x1f".join(native))
PY
)" || { echo "zam-build: cannot parse zam.toml" >&2; exit 1; }

project_name="$(printf '%s\n' "$parse_out" | sed -n '1p')"
[[ -n "$project_name" ]] || { echo "zam-build: cannot read project name from zam.toml" >&2; exit 1; }
native_line="$(printf '%s\n' "$parse_out" | sed -n '2p')"
native_sources=()
if [[ -n "$native_line" && "$native_line" != "NATIVE=" ]]; then
    IFS=$'\x1f' read -r -a native_sources <<<"${native_line#NATIVE=}"
fi

cache_base="${ZAMAK_CACHE_DIR:-$build_dir/.zam-cache}"

# ── Cache hygiene: project-owned objects + link results ─────────────────────
# mode=invalidate: drop the objects keyed to our [native] sources (mapped by
#   the last successful build's keymap) plus every cached link result. Vendor
#   objects and .zmo modules stay valid.
# mode=failed: additionally drop every cache file that did not exist before
#   the failed build, so a partial/corrupt object from an interrupted or
#   failed compile can never be served as a HIT by a later build.
# If the keymap is missing, fall back to dropping every native object: a
# correctness-first rebuild is preferable to risking a stale HIT.
clean_cache() {
    local mode="$1"
    local snapshot="${2:-}"
    [[ -d "$cache_base" ]] || return 0
    python3 - "$cache_base" "$keymap_file" "$mode" "$snapshot" "${native_sources[@]}" <<'PY'
import os, re, sys
cache, keymap, mode, snapshot = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
project_sources = set(sys.argv[5:])
ours = set()
have_keymap = os.path.isfile(keymap)
if have_keymap:
    for line in open(keymap, encoding="utf-8", errors="replace"):
        m = re.match(r"([0-9a-f]+) (\S+\.c)$", line.strip())
        if m and m.group(2) in project_sources:
            ours.add(m.group(1))
before = set()
if snapshot and os.path.isfile(snapshot):
    for line in open(snapshot, encoding="utf-8", errors="replace"):
        name = line.strip()
        if name.startswith("./"):
            name = name[2:]
        if name:
            before.add(name)
removed = 0
def unlink(name):
    global removed
    path = os.path.join(cache, name)
    try:
        if os.path.isfile(path) or os.path.islink(path):
            os.unlink(path)
            removed += 1
    except OSError:
        pass
for name in os.listdir(cache):
    if mode == "failed" and name not in before:
        unlink(name)
        continue
    if name.endswith(".obj") or name.endswith(".obj.sha256"):
        key = name[:-4] if name.endswith(".obj") else name[:-len(".obj.sha256")]
        if not have_keymap or any(key.startswith(k) for k in ours):
            unlink(name)
        continue
    if name.endswith(".exe") or name.endswith(".exe.sha256"):
        unlink(name)
label = "cleaned" if mode == "failed" else "invalidated"
print(f"zam-build: {label} {removed} cache files (project objects + link results)")
PY
}

# ── Effective include arguments (must mirror zam 0.2.0's actual cc1 flags) ──
# strace of zam 0.2.0 (docs/D2B-ZAMAK-TOOLCHAIN.md): each native source is
# compiled with -O2 -std=c11 -funroll-loops, -I <its own directory>, plus
# -I paths for the vendored libui-ng checkout (root/common/unix on Linux),
# plus the GTK3 pkg-config cflags. The manifest has no defines/flags field.
declare -a inc_args=()
declare -a inc_dirs_seen=()
native_sources_empty=false
[[ ${#native_sources[@]} -eq 0 ]] && native_sources_empty=true
source_dirs="$(if $native_sources_empty; then echo ""; else printf '%s\n' "${native_sources[@]}" | xargs -n1 dirname | sort -u; fi)"
for d in $source_dirs; do
    inc_args+=("-I" "$project_dir/$d")
    inc_dirs_seen+=("$d")
done
# Vendored libui-ng headers live inside the cache; any existing cache dir
# works (the vendor checkout name is content-addressed and stable).
for vendor_root in "$build_dir"/.zam-cache/vendor/libui-ng-*; do
    [[ -d "$vendor_root" ]] || continue
    inc_args+=("-I" "$vendor_root")
    [[ -d "$vendor_root/common" ]] && inc_args+=("-I" "$vendor_root/common")
    [[ -d "$vendor_root/unix" ]] && inc_args+=("-I" "$vendor_root/unix")
done
if pkg-config --exists gtk+-3.0; then
    # shellcheck disable=SC2207
    gtk_args=($(pkg-config --cflags gtk+-3.0))
    inc_args+=("${gtk_args[@]}")
fi

# ── Transitive #include closure per source (cc -MM follows "x.c"/"x.h") ────
# Per-source hash so the log can name exactly which units must be invalidated.
declare -A source_closure_hash=()
declare -A file_content_hash=()   # content hash cache shared across sources
declare -a scan_failed_sources=()
scanner_failed=0
for src in "${native_sources[@]}"; do
    [[ -f "$src" ]] || { echo "zam-build: listed source '$src' does not exist" >&2; exit 1; }
    # Mirror zam 0.2.0's compile flags (-std=c11 -O2 -funroll-loops) so
    # conditional includes resolve exactly as the real compiler sees them.
    if ! deps="$(cc -MM -std=c11 -O2 -funroll-loops "${inc_args[@]}" "$src" 2>"$build_dir/.zam-scan-err")"; then
        # A missing/renamed dependency (or missing vendored headers before the
        # first zam build) makes the scan fail. Keep scanning the other units
        # instead of stopping at the first failure; the degraded fingerprint
        # below hashes the whole source tree so deleted/renamed files still
        # change it deterministically.
        scanner_failed=1
        scan_failed_sources+=("$src")
        continue
    fi
    # The closure hash must cover the CONTENT of every dependency (a path
    # list alone cannot see an edit inside an included file - that was the
    # round-2 bug). Dep files are hashed once across sources.
    dep_list="$(printf '%s' "$deps" | python3 -c '
import sys
# Join backslash continuations, unescape escaped chars, drop the target
# prefix, then split on spaces that are not escaped - path-safe, no eval.
raw = sys.stdin.read()
raw = raw.replace("\\\n", " ").replace("\n", " ")
raw = raw.split(":", 1)[1] if ":" in raw else raw
deps, cur = [], []
i = 0
while i < len(raw):
    c = raw[i]
    if c == "\\" and i + 1 < len(raw):
        cur.append(raw[i+1]); i += 2; continue
    if c in " \t":
        if cur: deps.append("".join(cur)); cur = []
        i += 1; continue
    cur.append(c); i += 1
if cur: deps.append("".join(cur))
for d in sorted(set(x for x in deps if x and x != "|")):
    print(d)
')"
    [[ -n "$dep_list" ]] || { echo "zam-build: empty dependency list for '$src'" >&2; exit 1; }
    closure="$src"
    while IFS= read -r dep; do
        [[ -f "$dep" ]] || continue
        if [[ -z "${file_content_hash[$dep]:-}" ]]; then
            file_content_hash[$dep]="$(sha256sum "$dep" | cut -d' ' -f1)"
        fi
        closure+=$'\x1f'"$dep=${file_content_hash[$dep]}"
    done <<<"$dep_list"
    source_closure_hash["$src"]="$(printf '%s' "$closure" | sha256sum | cut -d' ' -f1)"
done

if (( scanner_failed )); then
    # Fallback fingerprint: hash every regular file under the project's source
    # directories (relative path + content). Deleting or renaming a dependency
    # changes the path list; editing one changes its content hash. This keeps
    # the degraded fingerprint sensitive to the same edits the full closure
    # tracks, so a failed scan can never silently reuse stale objects.
    fallback_tree_hash="$(
        for d in $source_dirs; do
            [[ -d "$project_dir/$d" ]] || continue
            (cd "$project_dir" && find "$d" -type f -print0 | sort -z | xargs -0 -r sha256sum)
        done | sha256sum | cut -d' ' -f1
    )"
    fingerprint_input="$(
        {
            printf 'scanner-degraded\n'
            printf 'zam-version=%s\n' "$(zam --version 2>/dev/null || echo unknown)"
            printf 'sources=%s\n' "${native_sources[*]}"
            printf 'failed=%s\n' "${scan_failed_sources[*]}"
            for src in "${native_sources[@]}"; do
                printf '%s  %s\n' "${source_closure_hash[$src]:-unscanned}" "$src"
            done
            printf 'fallback-tree=%s\n' "$fallback_tree_hash"
            printf 'zam-toml=%s\n' "$(sha256sum zam.toml | cut -d' ' -f1)"
        } | sha256sum | cut -d' ' -f1
    )"
    fingerprint="$fingerprint_input-degraded"
else
    fingerprint_input="$(
        {
            printf 'zam-version=%s\n' "$(zam --version 2>/dev/null || echo unknown)"
            printf 'sources=%s\n' "${native_sources[*]}"
            for src in "${native_sources[@]}"; do
                printf '%s  %s\n' "${source_closure_hash[$src]}" "$src"
            done
            # Normalize machine-specific absolute paths out of the inc-args:
            # the project dir and the cache base move between machines/runs
            # without changing what the compiler effectively sees.
            norm_args=("${inc_args[@]}")
            for i in "${!norm_args[@]}"; do
                norm_args[$i]="${norm_args[$i]//"$cache_base"/<cache>}"
                norm_args[$i]="${norm_args[$i]//"$project_dir"/<proj>}"
            done
            printf 'inc-args=%s\n' "${norm_args[*]}"
            printf 'cc=%s %s %s\n' "$(command -v cc)" "$(cc --version | head -1)" "$(cc -dumpmachine 2>/dev/null)"
            printf 'zam-toml=%s\n' "$(sha256sum zam.toml | cut -d' ' -f1)"
        } | sha256sum | cut -d' ' -f1
    )"
    fingerprint="$fingerprint_input"
fi

# ── Read the last successful state ──────────────────────────────────────────
last_fp="" last_output="" last_sha=""
if [[ -f "$state_file" ]]; then
    last_fp="$(sed -n 's/^fingerprint=//p' "$state_file" | head -1)"
    last_output="$(sed -n 's/^output=//p' "$state_file" | head -1)"
    last_sha="$(sed -n 's/^output_sha256=//p' "$state_file" | head -1)"
fi

cache_reused=false
if [[ -n "$last_fp" && "$last_fp" == "$fingerprint" && -n "$last_output" ]] \
   && [[ -x "$project_dir/${last_output#./}" ]] \
   && [[ "$(sha256sum "${last_output#./}" | cut -d' ' -f1)" == "$last_sha" ]]; then
    cache_reused=true
    echo "zam-build: native fingerprint unchanged and output verified — running zam build against the warm cache"
else
    echo "zam-build: native fingerprint changed (${last_fp:-none} -> ${fingerprint:0:16}…) — invalidating project-owned cache objects"
    # Selective invalidation: drop exactly the objects zam could serve stale
    # (those keyed to our [native] sources, mapped via the last successful
    # build's keymap) and every cached link result. Vendor objects and .zmo
    # modules stay valid.
    clean_cache invalidate
    # Quarantine the previous outputs so no stale/residue file can collide
    # with the new build (zam 0.2.0's "corrupt cache entry" failure mode).
    for old_out in "$build_dir/${project_name}-"*; do
        [[ -e "$old_out" ]] || continue
        mv "$old_out" "$old_out.prev"
    done
fi

# Snapshot the cache before the build so a failed build can remove every file
# it created (partial objects, new link results, new .zmo modules).
cache_snapshot=""
if [[ -d "$cache_base" ]]; then
    cache_snapshot="$build_dir/.zam-cache-before.$$"
    (cd "$cache_base" && find . -type f -print | sort) >"$cache_snapshot"
fi

# ── Always run the real build (A: the fingerprint never replaces the build) ──
echo "zam-build: running zam build (cache: $cache_base)"
build_ok=true
if ! ZAMAK_CACHE_DIR="$cache_base" zam build . 2>&1 | tee "$last_log"; then
    build_ok=false
fi
if $build_ok; then
    new_output="$(sed -n 's/^OUTPUT //p' "$last_log" | tail -1)"
    if [[ -z "$new_output" ]]; then
        new_output="$(ls -t "$build_dir/${project_name}-"* 2>/dev/null | grep -v '\.prev$' | head -1 || true)"
        [[ -n "$new_output" ]] && new_output="./${new_output#"$project_dir"/}"
    fi
    rel="${new_output#./}"
    if [[ -z "$rel" || ! -f "$rel" || ! -x "$rel" ]]; then
        build_ok=false
        echo "zam-build: zam build produced no usable executable (OUTPUT=$new_output)" >&2
    fi
fi

if ! $build_ok; then
    # A failed build must not leave cache objects a later build could reuse:
    # drop project-owned objects, link results, and every file this failed
    # build created. The previous good binary and the recorded success state
    # stay untouched.
    clean_cache failed "$cache_snapshot"
    rm -f "$cache_snapshot" "$build_dir/.zam-scan-err"
    # Restore the quarantined previous binary; never record success on failure.
    for prev in "$build_dir/${project_name}-"*.prev; do
        [[ -e "$prev" ]] || continue
        mv "$prev" "${prev%.prev}"
    done
    echo "zam-build: FAILED — previous output restored, success state untouched, failed-build cache objects removed" >&2
    exit 1
fi
rm -f "$cache_snapshot"

new_sha="$(sha256sum "$rel" | cut -d' ' -f1)"
# Refresh the key map from THIS successful build (OBJECT lines), atomically.
# Only project-owned sources are recorded: vendor objects stay valid across
# project edits and must never be invalidated by our keymap.
python3 - "$last_log" "$keymap_file.tmp.$$" "${native_sources[@]}" <<'PY'
import re, sys
project_sources = set(sys.argv[3:])
keys = {}
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    m = re.match(r"OBJECT (?:MISS|HIT) ([0-9a-f]+) (\S+\.c)$", line.strip())
    if m and m.group(2) in project_sources:
        keys[m.group(1)] = m.group(2)
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    for k, src in sorted(keys.items()):
        fh.write(f"{k} {src}\n")
PY
mv -f "$keymap_file.tmp.$$" "$keymap_file"
tmp_state="$state_file.tmp.$$"
{
    echo "fingerprint=$fingerprint"
    echo "output=./$rel"
    echo "output_sha256=$new_sha"
    echo "generated_by=scripts/zam-build.sh"
} >"$tmp_state"
mv -f "$tmp_state" "$state_file"   # atomic update

# Success: drop the quarantined copies and prune superseded outputs (a
# .zm-only change produces a new link key; the old binary is then obsolete —
# the state file names the one true current output). Never touch helpers.
current_bin="$(cd "$build_dir" && realpath --relative-to="$build_dir" "$rel" 2>/dev/null || basename "$rel")"
for stale_out in "$build_dir/${project_name}-"*; do
    [[ -e "$stale_out" ]] || continue
    [[ "$(basename "$stale_out")" == "$(basename "$current_bin")" ]] && continue
    rm -f "$stale_out"
done
rm -f "$build_dir/${project_name}-"*.prev
rm -f "$build_dir/.zam-scan-err"

if $cache_reused; then
    echo "zam-build: OK (warm) — output $rel (sha ${new_sha:0:16}…)"
else
    echo "zam-build: OK — output $rel (sha ${new_sha:0:16}…, fingerprint ${fingerprint:0:16}… recorded)"
fi
