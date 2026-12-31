#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# R11: formal production-release build.
#
# The release reuses the existing production-clean profile (m0-installed-release)
# unchanged: page-cache gate enabled, cross-process / advise / workingset gates
# disabled, production runtime (gui_runtime_prod.c, async_privileged_production.c,
# gui_window_prod.c) with no CI hooks. That profile already carries the formal
# feature set -- default file-first balanced clean (unprivileged), manual M0
# global page-cache clean with confirmation + Polkit authorization, system tray,
# real-time memory diagnostics, auto-clean rule editor, settings persistence and
# recovery, result explanations and stop reasons -- while keeping M1 PAGEOUT,
# scope-slab, global slab, app coop release and default auto clean off.
#
# What this script adds on top of the clean profile is the release packaging:
#   - the accepted artifact is renamed memreduct-zamak-production-release;
#   - the page-cache helper and the Polkit policy are copied next to it so the
#     artifact directory is self-contained for scripts/install-arch.sh
#     --production-release;
#   - production-release-sha256.txt binds GUI + helper + policy (the installer
#     preflight refuses any byte that does not match);
#   - the gate disassembly proof and the P3A ABI run are repeated on the
#     release binary itself.
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/release/production-release}"
mkdir -p "$artifact_dir"
cd "$root"

# 1. Clean build through the existing production-clean profile.
ARTIFACT_DIR="$artifact_dir" bash "$root/scripts/ci/build-production-clean-gui.sh"

clean_bin="$artifact_dir/memreduct-zamak-production-clean"
release_bin="$artifact_dir/memreduct-zamak-production-release"
[[ -f "$clean_bin" && -x "$clean_bin" ]] || { echo 'production-clean build produced no binary' >&2; exit 1; }
mv -f -- "$clean_bin" "$release_bin"
rm -f -- "$artifact_dir/production-clean-sha256.txt"

# 2. Self-contained artifact directory: helper + policy next to the GUI.
helper="$artifact_dir/memreduct-zamak-helper"
[[ -f "$helper" && -x "$helper" ]] || { echo 'production-clean build produced no helper' >&2; exit 1; }
policy_name='io.github.milchstrasse_endless10.memreduct.zamak.policy'
cp -- "$root/packaging/polkit-1/actions/$policy_name" "$artifact_dir/$policy_name"
chmod 0644 "$artifact_dir/$policy_name"

# 3. Accepted SHA-256 manifest (sha256sum format, names relative to this dir).
(
    cd "$artifact_dir"
    sha256sum memreduct-zamak-production-release memreduct-zamak-helper "$policy_name" \
        > production-release-sha256.txt
)
cat "$artifact_dir/production-release-sha256.txt"

# 4. Gate disassembly proof on the release binary itself.
bash "$root/scripts/ci/verify-gate-disassembly.sh" \
    "$release_bin" \
    'mr_production_clean_enabled=1,mr_xproc_capability_enabled=0,mr_crossproc_advise_enabled=0,mr_workingset_gui_enabled=0' \
    --output "$artifact_dir/gate-disassembly.txt"

# 5. P3A preferences ABI real run against the release binary.
# gdb aborts with "bit out of range 0 - FD_SETSIZE on fd_set" when the invoking
# shell has more than FD_SETSIZE descriptors open (a long-lived desktop session
# can). Spawn the script through python3 subprocess, which closes every
# inherited descriptor above stderr before exec, so the ABI leg measures the
# binary instead of the caller's fd table.
mkdir -p "$artifact_dir/p3a-abi"
python3 - "$root/scripts/ci/p3a-preferences-abi.sh" "$release_bin" \
    "$artifact_dir/p3a-abi" "$artifact_dir/p3a-abi.log" <<'PY'
import os, subprocess, sys
script, binary, abi_dir, log_path = sys.argv[1:5]
env = dict(os.environ)
env["ARTIFACT_DIR"] = abi_dir
done = subprocess.run(["bash", script, binary], env=env, close_fds=True,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                      text=True)
with open(log_path, "w", encoding="utf-8") as log:
    log.write(done.stdout)
sys.stdout.write(done.stdout)
sys.exit(done.returncode)
PY

# 6. Profile summary.
{
    printf 'profile=production-release\n'
    printf 'base_profile=m0-installed-release\n'
    printf 'pagecache_gate=enabled\n'
    printf 'crossproc_gate=disabled\n'
    printf 'advise_gate=disabled\n'
    printf 'workingset_gate=disabled\n'
    printf 'runtime=production-no-test-hooks\n'
    printf 'helper=memreduct-zamak-helper\n'
    printf 'policy=%s\n' "$policy_name"
} | tee "$artifact_dir/profile.txt"
printf 'Production-release GUI + helper + policy built successfully.\n' | tee "$artifact_dir/build-result.txt"
