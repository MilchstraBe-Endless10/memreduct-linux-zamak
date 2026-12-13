#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the normal opt-in M1.3 GUI candidate without CI/test hooks. This does
# not install anything or run a reclaim request. The default zam.toml keeps both
# privileged capabilities disabled.
set -Eeuo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
artifact_dir="${ARTIFACT_DIR:-$root/artifacts/p3c-crossproc}"
profile="${1:-m1-opt-in-candidate}"
case "$profile" in
  m1-opt-in-candidate|m0+m1-candidate) ;;
  *) printf 'Unknown production profile: %s\n' "$profile" >&2; exit 2 ;;
esac
mkdir -p "$artifact_dir"
work="$(mktemp -d "$artifact_dir/build-tree.XXXXXX")"
cleanup() { rm -rf -- "$work"; }
trap cleanup EXIT
cd "$root"

version="$(zam --version 2>&1 | tee "$artifact_dir/zamak-version.log")"
[[ "$version" == "0.2.0" ]] || {
  printf 'Expected Zamak 0.2.0, received %s\n' "$version" >&2
  exit 1
}
python3 scripts/verify_project.py 2>&1 | tee "$artifact_dir/project-verification.log"
for file in scripts/*.sh scripts/ci/*.sh; do bash -n "$file"; done
python3 -m unittest discover -s tests -v 2>&1 | tee "$artifact_dir/c-safety-tests.log"
zam check . 2>&1 | tee "$artifact_dir/zam-check.log"

cp -a zam.toml src native "$work/"
python3 - "$work/zam.toml" "$profile" <<'PY'
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
profile = sys.argv[2]
text = path.read_text()
replacements = {
    '"native/gui_test.c"': '"native/gui_runtime_prod.c"',
    '"native/async_privileged.c"': '"native/async_privileged_production.c"',
    '"native/gui_window_ci.c"': '"native/gui_window_prod.c"',
    '"native/production_crossproc_gate_default.c"': '"native/production_crossproc_gate_enabled.c"',
    '"native/production_advise_gate_default.c"': '"native/production_advise_gate_enabled.c"',
    '"native/production_workingset_gate_default.c"': '"native/production_workingset_gate_enabled.c"',
}
for old, new in replacements.items():
    assert text.count(old) == 1, f"expected exactly one {old} entry"
    text = text.replace(old, new)
clean_default = '"native/production_clean_gate_default.c"'
clean_m0_m1 = '"native/production_clean_gate_m0_m1_candidate.c"'
assert text.count(clean_default) == 1
assert '"native/production_clean_gate_enabled.c"' not in text
assert clean_m0_m1 not in text
if profile == "m0+m1-candidate":
    text = text.replace(clean_default, clean_m0_m1)
    assert clean_m0_m1 in text and clean_default not in text
path.write_text(text)
PY
cp "$work/zam.toml" "$artifact_dir/zam.toml"
grep -q 'production_crossproc_gate_enabled.c' "$artifact_dir/zam.toml"
grep -q 'production_advise_gate_enabled.c' "$artifact_dir/zam.toml"
grep -q 'production_workingset_gate_enabled.c' "$artifact_dir/zam.toml"
grep -q 'gui_runtime_prod.c' "$artifact_dir/zam.toml"
grep -q 'async_privileged_production.c' "$artifact_dir/zam.toml"
grep -q 'gui_window_prod.c' "$artifact_dir/zam.toml"
! grep -q 'gui_test.c' "$artifact_dir/zam.toml"
! grep -q 'production_advise_gate_default.c' "$artifact_dir/zam.toml"
pagecache_gate=default-disabled
if [[ "$profile" == "m0+m1-candidate" ]]; then
  grep -q 'production_clean_gate_m0_m1_candidate.c' "$artifact_dir/zam.toml"
  ! grep -q 'production_clean_gate_default.c' "$artifact_dir/zam.toml"
  ! grep -q 'production_clean_gate_enabled.c' "$artifact_dir/zam.toml"
  pagecache_gate=enabled
else
  grep -q 'production_clean_gate_default.c' "$artifact_dir/zam.toml"
  ! grep -q 'production_clean_gate_m0_m1_candidate.c' "$artifact_dir/zam.toml"
  ! grep -q 'production_clean_gate_enabled.c' "$artifact_dir/zam.toml"
fi
printf 'profile=%s\ncrossproc_gate=enabled\nadvise_gate=enabled\npagecache_gate=%s\nruntime=production-no-test-hooks\n' \
  "$profile" "$pagecache_gate" | tee "$artifact_dir/gate-selection.txt"

cd "$work"
zam test . 2>&1 | tee "$artifact_dir/zam-test.log"
# Unified build gate (per-run cache lives in the work tree's build/.zam-cache).
"$root/scripts/zam-build.sh" "$work" 2>&1 | tee "$artifact_dir/zam-build.log"
binary_rel="$(sed -n 's/^OUTPUT //p' "$artifact_dir/zam-build.log" | tail -n 1)"
[[ -n "$binary_rel" && -x "$binary_rel" ]] || {
  printf 'Zamak did not produce an executable (OUTPUT=%s).\n' "$binary_rel" >&2
  exit 1
}
binary_name=memreduct-zamak-production-crossproc-candidate
if [[ "$profile" == "m0+m1-candidate" ]]; then
  binary_name=memreduct-zamak-production-m0-m1-candidate
fi
binary="$artifact_dir/$binary_name"
install -m 0755 "$binary_rel" "$binary"

expected_xproc_protocol="$(sed -nE 's/^#define MR_XPROC_PROTOCOL_VERSION ([0-9]+)$/\1/p' native/crossproc_helper.h)"
[[ "$expected_xproc_protocol" =~ ^[0-9]+$ ]] || {
  printf 'Could not read the expected Crossproc protocol version.\n' >&2
  exit 1
}
protocol_marker="MR_XPROC_PROTOCOL_ABI=$expected_xproc_protocol;"
strings "$binary" | grep -aF -- "$protocol_marker" >/dev/null || {
  printf 'Production GUI has a stale or missing Crossproc protocol marker (expected %s).\n' \
    "$protocol_marker" >&2
  exit 1
}
printf 'crossproc_protocol=%s\n' "$expected_xproc_protocol" | tee "$artifact_dir/crossproc-protocol.log"

nm "$binary" >"$artifact_dir/symbols.txt"
grep -q ' T mr_xproc_capability_enabled$' "$artifact_dir/symbols.txt"
! grep -q 'production_crossproc_gate_default' "$artifact_dir/symbols.txt"
grep -q ' T mr_production_clean_enabled$' "$artifact_dir/symbols.txt"
if [[ "$profile" == "m0+m1-candidate" ]]; then
  grep -q ' T mr_build_profile_m0_m1_candidate$' "$artifact_dir/symbols.txt"
else
  ! grep -q 'mr_build_profile_m0_m1_candidate' "$artifact_dir/symbols.txt"
fi
if grep -Eq 'mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_' "$artifact_dir/symbols.txt"; then
  printf 'Test or fake-authorization symbol leaked into production candidate.\n' >&2
  exit 1
fi
if strings "$binary" | grep -E 'MEMREDUCT_CI|MEMREDUCT_TEST|P2C_FONT_CANDIDATE' >/dev/null; then
  printf 'Test-only environment hook leaked into production candidate.\n' >&2
  exit 1
fi
# ---------------------------------------------------------------------------
# Gate disassembly proof (see the long note in build-production-clean-gui.sh and
# docs/Q18-C-GATE-FORENSICS.md §6). nm proves presence; only disassembly proves the
# function body actually returns the constant the profile claims.
#
# Expected states per profile:
#   m1-opt-in-candidate : crossproc on, page-cache off
#   m0+m1-candidate     : crossproc on, page-cache on
# mr_crossproc_advise_enabled is enabled in both profiles since 2026-11-27:
# the capability switch is the production_advise_gate_enabled.c translation
# unit (owner-approved, Q18-C-GATE-FORENSICS.md §8); run-time approval remains
# the second gate.
# ---------------------------------------------------------------------------
if [[ "$profile" == "m0+m1-candidate" ]]; then
  gate_spec='mr_production_clean_enabled=1,mr_xproc_capability_enabled=1,mr_crossproc_advise_enabled=1,mr_workingset_gui_enabled=1'
else
  gate_spec='mr_production_clean_enabled=0,mr_xproc_capability_enabled=1,mr_crossproc_advise_enabled=1,mr_workingset_gui_enabled=1'
fi
bash "$root/scripts/ci/verify-gate-disassembly.sh" "$binary" "$gate_spec" \
  --output "$artifact_dir/gate-disassembly.txt" \
  | tee -a "$artifact_dir/gate-selection.txt"

sha256sum "$binary" | tee "$artifact_dir/binary-sha256.txt"

# Q18-C: build the workingset helper into build/ (the installer's fixed source
# path) and stage a copy next to the GUI candidate. Same discipline as the
# memreduct-zamak-helper staging in build-production-clean-gui.sh:
# compile only, install nothing, no setcap, no polkit. The helper core and the
# thin entry point are separate translation units so tests can link the core
# alone; the shipped binary is main + core.
expected_ws_protocol="$(sed -nE 's/^#define MR_WORKINGSET_PROTOCOL_VERSION ([0-9]+)$/\1/p' native/workingset_helper.h)"
[[ "$expected_ws_protocol" =~ ^[0-9]+$ ]] || {
  printf 'Could not read the expected Workingset protocol version.\n' >&2
  exit 1
}
mkdir -p build
cc -std=c11 -O2 -Wall -Wextra -Werror -pedantic \
   -fstack-protector-strong -D_FORTIFY_SOURCE=2 \
   -o build/memreduct-zamak-workingset-helper \
   native/workingset_main.c native/workingset_helper.c
# The installer and the GUI preflight scan this binary for the exact marker;
# assert it here so a marker regression fails the build, not the install.
grep -aFq -- "MR_WORKINGSET_PROTOCOL_ABI=${expected_ws_protocol};" \
  build/memreduct-zamak-workingset-helper || {
  printf 'Workingset helper binary is missing the protocol marker MR_WORKINGSET_PROTOCOL_ABI=%s;\n' \
    "$expected_ws_protocol" >&2
  exit 1
}
install -m 0755 build/memreduct-zamak-workingset-helper \
  "$artifact_dir/memreduct-zamak-workingset-helper"
sha256sum "$artifact_dir/memreduct-zamak-workingset-helper" \
  | tee -a "$artifact_dir/binary-sha256.txt"

printf 'Built profile=%s without test hooks; no install or reclaim request was run.\n' "$profile" \
  | tee "$artifact_dir/build-result.txt"
