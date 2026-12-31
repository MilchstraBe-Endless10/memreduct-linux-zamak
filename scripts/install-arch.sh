#!/usr/bin/env bash
# Install Mem Reduct Zamak: the GUI stays unprivileged, one root-owned helper
# and one Polkit action are the only privileged surface.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

candidate_gui=''
candidate_mode=0
release_mode=0
preflight_only=0
# F-07: --manifest prints exactly the absolute paths this script would write and
# exits before anything is installed. It runs no install(1) and needs no root.
# tests/test_install_uninstall_package.py compares that list with the shippable
# file list, so "what the package declares" and "what the script writes" cannot
# drift apart without a test going red.
manifest_only=0
usage() {
    printf 'Usage: %s [--manifest | --production-release ABSOLUTE_GUI_PATH | --check-production-release ABSOLUTE_GUI_PATH | --m0-m1-candidate ABSOLUTE_GUI_PATH | --check-m0-m1-candidate ABSOLUTE_GUI_PATH]\n' "$0" >&2
    exit 2
}
if (($#)) && [[ "$1" == '--manifest' ]]; then
    (($# == 1)) || usage
    manifest_only=1
    set --
fi
if (($#)); then
    (($# == 2)) || usage
    case "$1" in
        --production-release) release_mode=1 ;;
        --check-production-release) release_mode=1; preflight_only=1 ;;
        --m0-m1-candidate) candidate_mode=1 ;;
        --check-m0-m1-candidate) candidate_mode=1; preflight_only=1 ;;
        *) usage ;;
    esac
    candidate_gui="$2"
    [[ "$candidate_gui" == /* ]] || {
        echo 'Candidate GUI path must be absolute.' >&2
        exit 2
    }
fi
# R11: the default path used to install build/memreduct_zamak-* -- the CI-hook
# build (gui_test.c / gui_window_ci.c / async_privileged.c). That artifact must
# never enter a formal install; the formal entry is --production-release with
# the accepted production-release artifact (see docs/R11-INSTALL-PLAN.md).
if ((release_mode == 0 && candidate_mode == 0 && manifest_only == 0)); then
    echo 'Refusing the default install: build/memreduct_zamak-* is the CI-hook build and must not be installed as the formal product.' >&2
    echo 'Use --production-release ABSOLUTE_GUI_PATH (preflight: --check-production-release).' >&2
    exit 2
fi

helper_source='build/memreduct-zamak-helper'
policy_source='packaging/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy'
if ((release_mode)); then
    # The production-release artifact directory is self-contained: the GUI,
    # the page-cache helper, the Polkit policy and the accepted SHA-256
    # manifest all sit next to each other.
    release_dir="$(dirname "$candidate_gui")"
    helper_source="$release_dir/memreduct-zamak-helper"
    policy_source="$release_dir/io.github.milchstrasse_endless10.memreduct.zamak.policy"
fi
# R8-R3 (B): transactional install support.
#   MEMREDUCT_ZAMAK_INSTALL_PREFIX redirects every /usr target under a sandbox
#   prefix so the install/rollback machinery can be tested WITHOUT root and
#   without touching the real system. It is a test-only override: production
#   runs never set it, and the preflight refuses a non-root run without it.
#   MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET simulates a mid-install failure at one
#   exact target so the restore path is exercised in CI.
prefix="${MEMREDUCT_ZAMAK_INSTALL_PREFIX:-}"
test_fail_at="${MEMREDUCT_ZAMAK_TEST_FAIL_AT_TARGET:-}"
if [[ -n "$prefix" ]]; then
    [[ "$prefix" == /* ]] || { echo 'Test prefix must be an absolute path.' >&2; exit 2; }
    echo "WARN test install prefix active: $prefix (test-only; never for production)" >&2
fi
tpath() { printf '%s' "$prefix$1"; }
expected_owner() {
    # System directories/files are owned 0:0 on a real system; inside a test
    # prefix the sandbox owner is the calling user.
    if [[ -n "$prefix" ]]; then printf '%s:%s' "$(id -u)" "$(id -g)"; else printf '0:0'; fi
}
running_as_root() { [[ -z "$prefix" ]] && (( $(id -u) == 0 )); }
# R8-R4 (A/B): shared manifest validation, restore loop and lock.
source "$root/scripts/lib/install_transaction.sh"
if ((preflight_only == 0 && manifest_only == 0)) && [[ -z "$prefix" ]] && (( $(id -u) != 0 )); then
    echo 'Install requires root (sudo). Nothing was written.' >&2
    exit 1
fi
# Cross-process reclaim is a separate privileged surface: its own binary, its
# own Polkit action, its own install path. Nothing here may merge the two.
xproc_helper_source='build/memreduct-zamak-crossproc-helper'
xproc_policy_source='packaging/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy'
xproc_helper_target='/usr/libexec/memreduct-zamak-crossproc-helper'
xproc_policy_target='/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy'
xproc_action_id='io.github.milchstrasse_endless10.memreduct.zamak.crossproc'
# Q18-F workingset helper. R8-R1 (A6): a DEDICATED Polkit action whose
# exec.path pins the real install path — the pre-R8 arrangement reused the
# crossproc action (exec.path of a DIFFERENT binary), so a pkexec of the
# workingset helper fell through to polkit's generic exec fallback instead
# of a reviewed action. The bridge preflight now verifies policy AND path.
ws_helper_source='build/memreduct-zamak-workingset-helper'
ws_helper_target='/usr/libexec/memreduct-zamak-workingset-helper'
ws_policy_source='packaging/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy'
ws_policy_target='/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy'
ws_action_id='io.github.milchstrasse_endless10.memreduct.zamak.workingset'
# The manifest answers "which paths would be written" and must work on a tree
# that has not been built yet -- that is exactly when a packager reads it.
if ((!manifest_only)) && ((release_mode == 0)); then
[[ -f "$helper_source" ]] || { echo 'First run: bash scripts/build-arch.sh' >&2; exit 1; }
[[ -f "$policy_source" ]] || { echo "Missing Polkit action definition: $policy_source" >&2; exit 1; }
fi
# The cross-process helper is optional at install time: a user who only wants
# page-cache cleaning must still be able to install. When it is absent the GUI
# reports "not installed" instead of failing to authorize.
have_xproc=0
# Manifest mode runs on an unbuilt tree, so the "are the files there" checks
# above are skipped; the reachability checks that need the installed files are
# skipped too. What remains is exactly what --manifest answers: the path list.
# The production-release profile ships ONLY the page-cache helper and its
# policy: the experimental cross-process / workingset privileged components
# are deliberately not installed.
if ((!manifest_only)) && ((release_mode == 0)) && [[ -e "$xproc_helper_source" || -e "$xproc_policy_source" ]]; then
    [[ -f "$xproc_helper_source" && ! -L "$xproc_helper_source" &&
       -f "$xproc_policy_source" && ! -L "$xproc_policy_source" ]] || {
        echo 'Cross-process helper and policy must both be regular, non-symlink files.' >&2
        exit 1
    }
    grep -Eq "^[[:space:]]*<action id=\"$xproc_action_id\">[[:space:]]*$" "$xproc_policy_source" || {
        echo 'Cross-process policy action ID does not match the fixed action.' >&2
        exit 1
    }
    grep -Fq "<annotate key=\"org.freedesktop.policykit.exec.path\">$xproc_helper_target</annotate>" \
        "$xproc_policy_source" || {
        echo 'Cross-process policy does not pin the fixed helper path.' >&2
        exit 1
    }
    # R8-R3 (B): the workingset policy gets an explicit pre-install
    # existence check so a missing file fails with a clear message instead
    # of a confusing grep-on-missing-file abort.
    [[ -f "$ws_policy_source" && ! -L "$ws_policy_source" ]] || {
        echo "Missing or symlinked workingset Polkit action: $ws_policy_source" >&2
        exit 1
    }
    grep -Eq "^[[:space:]]*<action id=\"$ws_action_id\">[[:space:]]*$" "$ws_policy_source" || {
        echo 'Workingset policy action ID does not match the fixed action.' >&2
        exit 1
    }
    grep -Fq "<annotate key=\"org.freedesktop.policykit.exec.path\">$ws_helper_target</annotate>" \
        "$ws_policy_source" || {
        echo 'Workingset policy exec.path does not match the install target; refusing (A6).' >&2
        exit 1
    }
    if command -v pkexec >/dev/null 2>&1 && command -v pkaction >/dev/null 2>&1; then
        have_xproc=1
    else
        echo 'WARN Polkit pkexec/pkaction is unavailable; cross-process helper will not be installed.' >&2
    fi
fi
if ((candidate_mode)) && ((have_xproc == 0)); then
    echo 'M0+M1 candidate installation requires the cross-process helper, policy, pkexec, and pkaction.' >&2
    exit 1
fi

if ((candidate_mode)); then
    [[ -f "$candidate_gui" && ! -L "$candidate_gui" && -x "$candidate_gui" ]] || {
        echo 'Candidate GUI must be an executable regular non-symlink file.' >&2
        exit 1
    }
    command -v nm >/dev/null 2>&1 && command -v strings >/dev/null 2>&1 || {
        echo 'Candidate validation requires nm and strings.' >&2
        exit 1
    }
    candidate_symbols="$(nm "$candidate_gui")"
    [[ "$(grep -c ' T mr_production_clean_enabled$' <<<"$candidate_symbols")" == 1 &&
       "$(grep -c ' T mr_xproc_capability_enabled$' <<<"$candidate_symbols")" == 1 &&
       "$(grep -c ' T mr_build_profile_m0_m1_candidate$' <<<"$candidate_symbols")" == 1 ]] || {
        echo 'Candidate GUI does not contain the exact M0+M1 candidate profile marker and both enabled gates.' >&2
        exit 1
    }
    if grep -Eq 'production_(clean|crossproc)_gate_default|mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_' <<<"$candidate_symbols" ||
       strings "$candidate_gui" | grep -E 'MEMREDUCT_CI|MEMREDUCT_TEST|P2C_FONT_CANDIDATE' >/dev/null; then
        echo 'Candidate GUI contains a disabled gate or test hook.' >&2
        exit 1
    fi
    bin="$candidate_gui"
else
    bin=''
fi

# --- R11: production-release preflight --------------------------------------
# The formal product artifact is the production-release build (the
# m0-installed-release profile: page-cache gate enabled, cross-process /
# advise / workingset gates disabled, production runtime with no CI hooks).
# This preflight proves the profile from the ELF itself -- gate bodies by
# disassembly, the required feature symbols, the absence of test hooks -- and
# binds the GUI, the page-cache helper and the Polkit policy to the accepted
# SHA-256 manifest that ships next to them. It writes nothing and needs no root.
release_gui_sha=''
release_helper_sha=''
release_policy_sha=''
production_release_preflight() {
    local gui="$1" dir helper policy manifest symbols sym anon_output anon_ready
    [[ -f "$gui" && ! -L "$gui" && -x "$gui" ]] || {
        echo 'Production-release GUI must be an executable regular non-symlink file.' >&2
        return 1
    }
    command -v nm >/dev/null 2>&1 && command -v strings >/dev/null 2>&1 && command -v objdump >/dev/null 2>&1 || {
        echo 'Production-release validation requires nm, strings and objdump.' >&2
        return 1
    }
    dir="$(dirname "$gui")"
    helper="$dir/memreduct-zamak-helper"
    policy="$dir/io.github.milchstrasse_endless10.memreduct.zamak.policy"
    manifest="$dir/production-release-sha256.txt"
    [[ -f "$helper" && ! -L "$helper" && -x "$helper" ]] || {
        echo "Production-release helper missing or not executable: $helper" >&2
        return 1
    }
    [[ -f "$policy" && ! -L "$policy" ]] || {
        echo "Production-release Polkit policy missing: $policy" >&2
        return 1
    }
    [[ -f "$manifest" && ! -L "$manifest" ]] || {
        echo "Production-release SHA-256 manifest missing: $manifest" >&2
        return 1
    }
    # Gate semantics, not just symbol presence: the disassembly verifier fails
    # on any body that is not the expected constant return.
    bash "$root/scripts/ci/verify-gate-disassembly.sh" "$gui" \
        'mr_production_clean_enabled=1,mr_xproc_capability_enabled=0,mr_crossproc_advise_enabled=0,mr_workingset_gui_enabled=0' \
        >/dev/null || {
        echo 'Production-release gate disassembly check failed (expected pagecache=1, crossproc=0, advise=0, workingset=0).' >&2
        return 1
    }
    symbols="$(nm "$gui")"
    if grep -Eq 'mr_gui_test_|mr_ci_emit|mr_start_reclaim_mock|mr_(xproc|cand)_test_|production_clean_gate_default|production_crossproc_gate_enabled|production_advise_gate_enabled|production_workingset_gate_enabled' <<<"$symbols" ||
       strings "$gui" | grep -Eq 'MEMREDUCT_CI|MEMREDUCT_TEST|P2C_FONT_CANDIDATE'; then
        echo 'Production-release GUI contains a test hook, a disabled gate or an experimental gate.' >&2
        return 1
    fi
    for sym in mr_production_clean_enabled mr_xproc_capability_enabled \
               mr_crossproc_advise_enabled mr_workingset_gui_enabled \
               mr_start_reclaim mr_reclaim_preflight mr_self_reclaim \
               mr_bal_bridge_policy_plan mr_bal_bridge_policy_run_batch \
               mr_bal_bridge_policy_finish mr_tray_start_default mr_tray_poll \
               mr_auto_gui_round mr_auto_gui_last_decision \
               mr_preferences_auto_enabled mr_preferences_set_auto_hysteresis \
               mr_zram_gui_refresh mr_gui_show_main_window; do
        grep -q " T $sym\$" <<<"$symbols" || {
            echo "Production-release GUI is missing required feature symbol: $sym" >&2
            return 1
        }
    done
    # Helper / policy pairing: the page-cache action pinned to the fixed helper
    # path, and a helper that is the page-cache helper (no experimental
    # cross-process / workingset protocol marker).
    grep -Fq '<action id="io.github.milchstrasse_endless10.memreduct.zamak.pagecache">' "$policy" || {
        echo 'Production-release policy does not define the page-cache action.' >&2
        return 1
    }
    grep -Fq '<annotate key="org.freedesktop.policykit.exec.path">/usr/libexec/memreduct-zamak-helper</annotate>' "$policy" || {
        echo 'Production-release policy does not pin the page-cache helper path.' >&2
        return 1
    }
    if grep -aqE 'MR_XPROC_PROTOCOL_ABI|MR_WORKINGSET_PROTOCOL_ABI' "$helper"; then
        echo 'Production-release helper carries an experimental protocol marker; refusing.' >&2
        return 1
    fi
    release_gui_sha="$(sha256sum "$gui" | awk '{print $1}')"
    release_helper_sha="$(sha256sum "$helper" | awk '{print $1}')"
    release_policy_sha="$(sha256sum "$policy" | awk '{print $1}')"
    grep -Fqx "$release_gui_sha  memreduct-zamak-production-release" "$manifest" || {
        echo 'Production-release GUI SHA-256 does not match the accepted manifest.' >&2
        return 1
    }
    grep -Fqx "$release_helper_sha  memreduct-zamak-helper" "$manifest" || {
        echo 'Production-release helper SHA-256 does not match the accepted manifest.' >&2
        return 1
    }
    grep -Fqx "$release_policy_sha  io.github.milchstrasse_endless10.memreduct.zamak.policy" "$manifest" || {
        echo 'Production-release policy SHA-256 does not match the accepted manifest.' >&2
        return 1
    }
    anon_ready=unknown
    if [[ -f "$root/scripts/check-anon-preflight.sh" ]]; then
        anon_output="$(bash "$root/scripts/check-anon-preflight.sh" 2>/dev/null || true)"
        anon_ready="$(printf '%s\n' "$anon_output" | sed -n 's/^anon_runtime_ready=//p' | tail -1)"
        [[ -n "$anon_ready" ]] || anon_ready=unknown
    fi
    printf 'Production-release preflight passed: profile=production-release pagecache_gate=enabled crossproc_gate=disabled advise_gate=disabled workingset_gate=disabled anon_policy=opt_in anon_default=off anon_runtime_ready=%s no_test_hooks=true gui_sha256=%s helper_sha256=%s policy_sha256=%s install=not_run\n' \
        "$anon_ready" "$release_gui_sha" "$release_helper_sha" "$release_policy_sha"
    return 0
}
if ((release_mode)); then
    production_release_preflight "$candidate_gui" || exit 1
    bin="$candidate_gui"
fi

expected_xproc_protocol=''
if ((have_xproc)); then
    expected_xproc_protocol="$(sed -nE 's/^#define MR_XPROC_PROTOCOL_VERSION ([0-9]+)$/\1/p' native/crossproc_helper.h)"
    [[ "$expected_xproc_protocol" =~ ^[0-9]+$ ]] || {
        echo 'Could not read the expected Crossproc helper protocol version.' >&2
        exit 1
    }
    [[ -f "$xproc_helper_source" && ! -L "$xproc_helper_source" && -x "$xproc_helper_source" ]] || {
        if ((candidate_mode)); then
            echo 'M0+M1 candidate requires an executable Crossproc helper binary.' >&2
            exit 1
        fi
        echo 'Crossproc helper is not an executable regular file; refusing to install it.' >&2
        exit 1
    }

    [[ -f "$ws_helper_source" && ! -L "$ws_helper_source" && -x "$ws_helper_source" ]] || {
        if ((candidate_mode)); then
            echo 'M0+M1 candidate requires an executable Workingset helper binary (run scripts/build-arch.sh first).' >&2
            exit 1
        fi
        echo 'Workingset helper is not an executable regular file; refusing to install it.' >&2
        exit 1
    }
    expected_ws_protocol="$(sed -nE 's/^#define MR_WORKINGSET_PROTOCOL_VERSION ([0-9]+)$/\1/p' native/workingset_helper.h)"
    [[ "$expected_ws_protocol" =~ ^[0-9]+$ ]] || {
        echo 'Could not read the expected Workingset helper protocol version.' >&2
        exit 1
    }
    # The marker must be in the WORKINGSET helper (the binary that gets scanned
    # at run time by the GUI preflight), not in the crossproc helper.
    grep -aFq -- "MR_WORKINGSET_PROTOCOL_ABI=${expected_ws_protocol};" "$ws_helper_source" || {
        echo 'Workingset helper binary does not carry the expected protocol marker; refusing to install it.' >&2
        exit 1
    }
    helper_protocol_marker="MR_XPROC_PROTOCOL_ABI=$expected_xproc_protocol;"
    if ((candidate_mode)); then
        strings "$candidate_gui" | grep -aF -- "$helper_protocol_marker" >/dev/null || {
            echo "Candidate GUI protocol mismatch: expected $expected_xproc_protocol." >&2
            exit 1
        }
    fi
    grep -aFq -- "$helper_protocol_marker" "$xproc_helper_source" || {
        echo "Crossproc helper protocol mismatch: expected $expected_xproc_protocol." >&2
        exit 1
    }
fi

# --- R8-R3 (B): every target is pre-checked, backed up, and restorable ------
#
# The install is a transaction:
#   1. pre-check every target: symlink refusal, owner, mode;
#   2. back up every existing target into a root:root 0700 directory with a
#      manifest (existed/target/owner/mode/sha256) and sha256sums.txt;
#   3. install; any failure (including a simulated one for tests) triggers
#      the EXIT trap, which restores the exact pre-install state;
#   4. after a successful install, re-verify every installed sha/owner/mode
#      and both Polkit policies.
# scripts/rollback-arch.sh restores a backup directory independently of this
# script and of uninstall-arch.sh.

expected_owner_value="$(expected_owner)"

verify_system_directory() {
    local directory="$1" owner mode permissions
    directory="$(tpath "$directory")"
    [[ -d "$directory" && ! -L "$directory" ]] || {
        echo "FAIL system directory is missing or a symlink: $directory" >&2
        return 1
    }
    owner="$(stat -c '%u:%g' -- "$directory")"
    [[ "$owner" == "$expected_owner_value" ]] || {
        echo "FAIL system directory owner is $owner, expected $expected_owner_value: $directory" >&2
        return 1
    }
    mode="$(stat -c '%a' -- "$directory")"
    permissions=$((8#$mode))
    (( (permissions & 0022) == 0 )) || {
        echo "FAIL system directory is group/world writable: $directory" >&2
        return 1
    }
}

verify_existing_target() {
    local target="$1" owner mode expected_mode="$2"
    target="$(tpath "$target")"
    if [[ -L "$target" ]]; then
        echo "FAIL refusing symlink at privileged target: $target" >&2
        return 1
    fi
    if [[ -e "$target" ]]; then
        [[ -f "$target" ]] || {
            echo "FAIL existing privileged target is not a regular file: $target" >&2
            return 1
        }
        owner="$(stat -c '%u:%g' -- "$target")"
        mode="$(stat -c '%a' -- "$target")"
        [[ "$owner" == "$expected_owner_value" && "$mode" == "$expected_mode" ]] || {
            echo "FAIL existing privileged target has unexpected owner/mode: $target ($owner $mode)" >&2
            return 1
        }
    fi
}

# The full install plan: every target, its mode and its staged name. One list
# drives the pre-check, the backup, the install and the post-verification, so
# a file added in one place cannot miss the other three.
plan_targets=()
plan_modes=()
plan_staged=()
plan_add() {
    plan_targets+=("$1")
    plan_modes+=("$2")
    plan_staged+=("$3")
}
plan_add /usr/bin/memreduct-zamak 755 memreduct-zamak
plan_add /usr/libexec/memreduct-zamak-helper 755 memreduct-zamak-helper
plan_add /usr/share/applications/memreduct-zamak.desktop 644 memreduct-zamak.desktop
plan_add /usr/share/licenses/memreduct-zamak/LICENSE 644 LICENSE
plan_add /usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md 644 THIRD-PARTY-NOTICES.md
plan_add /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy 644 memreduct-zamak.policy
if ((have_xproc)); then
    plan_add "$xproc_helper_target" 755 memreduct-zamak-crossproc-helper
    plan_add "$xproc_policy_target" 644 memreduct-zamak-crossproc.policy
    plan_add "$ws_helper_target" 755 memreduct-zamak-workingset-helper
    plan_add "$ws_policy_target" 644 memreduct-zamak-workingset.policy
fi

# Only directories that will actually RECEIVE a file are checked (and only
# for group/world writability — a hijack risk for privileged content).
# /usr/local/bin is deliberately absent: this installer never writes there
# (it is only an uninstall leftover), and its permissions are not ours to
# enforce (CI runners ship it world-writable).
# The strict pre-check runs only for a REAL install: --manifest must work
# without root on any host (F-07), and the candidate preflight never writes.
# Runtime context (root vs sandbox prefix) decides the expected owner.
if ((preflight_only == 0 && manifest_only == 0)); then
    for directory in /usr /usr/libexec /usr/share /usr/share/polkit-1 /usr/share/polkit-1/actions /usr/share/applications /usr/share/licenses /usr/share/doc; do
        verify_system_directory "$directory"
    done
    for ((i = 0; i < ${#plan_targets[@]}; i++)); do
        verify_existing_target "${plan_targets[i]}" "${plan_modes[i]}"
    done
fi

if ((candidate_mode == 0 && release_mode == 0)) && ((!manifest_only)); then
    mapfile -t candidates < <(find build -maxdepth 1 -type f -name 'memreduct_zamak-[0-9a-f]*' -perm /111 | sort)
    ((${#candidates[@]})) || { echo 'Zamak GUI binary not found in build/' >&2; exit 1; }
    if ((${#candidates[@]} > 1)); then
        echo 'Multiple Zamak GUI binaries found. Select a profile or rebuild in a clean tree.' >&2
        exit 1
    fi
    bin="${candidates[0]}"
fi
if ((preflight_only)); then
    if ((release_mode)); then
        # production_release_preflight already printed the summary line.
        exit 0
    fi
    printf 'Candidate preflight passed: profile=m0+m1-candidate pagecache_gate=enabled crossproc_gate=enabled helper_protocol=%s no_test_hooks=true install=not_run\n' \
        "$expected_xproc_protocol"
    exit 0
fi

# --- F-07: the file list ---------------------------------------------------
# One list, two consumers: --manifest prints it, install mode writes each entry.
# Anything added to the installer below must be added here, and the package test
# fails if a path is written through install(1) without being listed.
manifest_targets() {
    printf '%s\n' \
        /usr/bin/memreduct-zamak \
        /usr/libexec/memreduct-zamak-helper \
        /usr/share/applications/memreduct-zamak.desktop \
        /usr/share/licenses/memreduct-zamak/LICENSE \
        /usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md \
        /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy
    if ((have_xproc)); then
        printf '%s\n' \
            "$xproc_helper_target" \
            "$xproc_policy_target" \
            "$ws_helper_target" \
            "$ws_policy_target"
    fi
}
if ((manifest_only)); then
    manifest_targets
    exit 0
fi

# Install into a private staging directory first, then move into place, so a
# failure part-way cannot leave a half-written privileged helper behind.
stage="$(mktemp -d)"
backup_root=''
backup_dir=''
# Preliminary trap: from here to the transaction trap below NOTHING has been
# written to any install target, so a failure only needs to remove the
# staging tree and any half-created backup directory.
discard_incomplete() {
    rm -rf -- "$stage"
    [[ -z "$backup_dir" ]] || rm -rf -- "$backup_dir"
    [[ -z "${allowed_targets_file:-}" ]] || rm -f -- "$allowed_targets_file"
}
trap discard_incomplete EXIT

echo "Installing native GUI: $bin"
install -m 755 -D "$bin" "$stage/memreduct-zamak"
install -m 755 -D "$helper_source" "$stage/memreduct-zamak-helper"
install -m 644 -D packaging/memreduct-zamak.desktop "$stage/memreduct-zamak.desktop"
install -m 644 -D LICENSE "$stage/LICENSE"
install -m 644 -D THIRD-PARTY-NOTICES.md "$stage/THIRD-PARTY-NOTICES.md"
install -m 644 -D "$policy_source" "$stage/memreduct-zamak.policy"

# The helper is the only root-executed file: force explicit ownership/mode
# rather than inheriting whatever the build directory holds. chown 0:0 only
# happens in a real root install; a sandboxed test install keeps the caller's
# owner (checked against expected_owner_value everywhere else).
if running_as_root; then
    chown 0:0 "$stage/memreduct-zamak-helper"
fi
chmod 755 "$stage/memreduct-zamak-helper"

if ((have_xproc)); then
    install -m 755 -D "$xproc_helper_source" "$stage/memreduct-zamak-crossproc-helper"
    install -m 644 -D "$xproc_policy_source" "$stage/memreduct-zamak-crossproc.policy"
    if running_as_root; then chown 0:0 "$stage/memreduct-zamak-crossproc-helper"; fi
    chmod 755 "$stage/memreduct-zamak-crossproc-helper"
    install -m 755 -D "$ws_helper_source" "$stage/memreduct-zamak-workingset-helper"
    install -m 644 -D "$ws_policy_source" "$stage/memreduct-zamak-workingset.policy"
    if running_as_root; then chown 0:0 "$stage/memreduct-zamak-workingset-helper"; fi
    chmod 755 "$stage/memreduct-zamak-workingset-helper"
fi

# --- backup -----------------------------------------------------------------
# R8-R3 (B4/B5): every pre-install file is copied into a root:root 0700
# directory together with its exact owner/mode/sha256, so the rollback (this
# script's trap, or scripts/rollback-arch.sh standalone) can restore the
# byte-exact previous state.
if [[ -n "$prefix" ]]; then
    backup_root="$prefix/var/lib/memreduct-zamak-backup"
else
    backup_root="${MEMREDUCT_ZAMAK_BACKUP_ROOT:-/var/lib/memreduct-zamak-backup}"
fi
# R8-R4 (B): serialise installs and rollbacks -- a second transaction must
# fail fast instead of racing the first one's backup or restore.
install -d -m 700 "$backup_root"
transaction_lock "$backup_root/.install-lock" || exit 1
backup_dir="$backup_root/$(date +%Y%m%d-%H%M%S-%N)"
install -d -m 700 "$backup_root" "$backup_dir" "$backup_dir/files"
if running_as_root; then
    chown 0:0 "$backup_root" "$backup_dir" "$backup_dir/files"
fi
: > "$backup_dir/manifest.txt"
: > "$backup_dir/sha256sums.txt"
for ((i = 0; i < ${#plan_targets[@]}; i++)); do
    target="$(tpath "${plan_targets[i]}")"
    base="$(basename "${plan_targets[i]}")"
    # The manifest records the LOGICAL target path; the prefix (test sandbox)
    # is applied at restore time by whoever reads the manifest.
    if [[ -e "$target" ]]; then
        cp -- "$target" "$backup_dir/files/$base"
        owner="$(stat -c '%u:%g' -- "$target")"
        mode="$(stat -c '%a' -- "$target")"
        sha="$(sha256sum -- "$target" | awk '{print $1}')"
        printf 'existed\t%s\t%s\t%s\t%s\n' "${plan_targets[i]}" "$owner" "$mode" "$sha" >> "$backup_dir/manifest.txt"
        printf '%s  %s\n' "$sha" "$base" >> "$backup_dir/sha256sums.txt"
    else
        printf 'absent\t%s\t-\t-\t-\n' "${plan_targets[i]}" >> "$backup_dir/manifest.txt"
    fi
done
# R8-R4 (B): the manifest we just wrote must validate against the plan
# whitelist BEFORE anything is written to any target.
allowed_targets_file="$(mktemp)"
printf '%s\n' "${plan_targets[@]}" > "$allowed_targets_file"
transaction_validate_manifest "$backup_dir/manifest.txt" "$allowed_targets_file" || {
    echo 'FAIL backup manifest failed self-validation; aborting without writes.' >&2
    rm -rf -- "$stage" "$backup_dir"
    exit 1
}
# The backup must be trustworthy on its own: re-verify the recorded sums
# (an empty plan — nothing pre-existed — has nothing to verify).
if [[ -s "$backup_dir/sha256sums.txt" ]]; then
    (cd "$backup_dir/files" && sha256sum -c ../sha256sums.txt >/dev/null) || {
        echo 'FAIL backup verification failed before install; aborting.' >&2
        rm -rf -- "$stage" "$backup_dir"
        exit 1
    }
fi

# --- transaction (R8-R4 A): one state variable, one exit path ----------------
# transaction_committed is set ONLY after every post-install verification has
# passed. Every exit before that -- install failure, verification failure,
# INT/TERM/HUP, unexpected crash -- restores the exact pre-install state.
transaction_committed=0

transaction_cleanup() {
    local status=$?
    if ((transaction_committed)); then
        rm -rf -- "$stage"
        printf 'Backup of the previous state: %s\n' "$backup_dir"
        printf 'Rollback (if ever needed): bash scripts/rollback-arch.sh %s\n' "$backup_dir"
        return
    fi
    # Not committed: from here the restore itself must not be interrupted.
    trap '' INT TERM HUP
    echo 'Installation failed; restoring the pre-install files.' >&2
    if transaction_restore "$backup_dir" "$allowed_targets_file"; then
        echo 'Previous files were restored; nothing from this install remains.' >&2
    else
        echo 'FAIL restore could not be completed automatically; manual recovery required:' >&2
        echo "  sudo bash scripts/rollback-arch.sh $backup_dir" >&2
        status=1
    fi
    rm -f -- "$allowed_targets_file"
    exit "$status"
}
trap transaction_cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# Test-only injection (sandbox prefix only).
test_pause_after="${MEMREDUCT_ZAMAK_TEST_PAUSE_AFTER_TARGET:-}"
for ((i = 0; i < ${#plan_targets[@]}; i++)); do
    target="$(tpath "${plan_targets[i]}")"
    if [[ -n "$test_fail_at" && "$target" == "$test_fail_at" ]]; then
        echo "SIMULATED FAILURE at $target (test injection)" >&2
        exit 1
    fi
    install -m "${plan_modes[i]}" -D "$stage/${plan_staged[i]}" "$target"
    # Test-only injection (sandbox prefix only): pause after one target so a
    # TERM can arrive mid-install.
    if [[ -n "$prefix" && -n "$test_pause_after" && "$target" == "$test_pause_after" ]]; then
        sleep 5
    fi
done

# Re-assert permissions on the installed helpers: install(1) is not a
# security boundary, and a wrong owner would let a normal user swap the binary.
if running_as_root; then
    chown 0:0 "$(tpath /usr/libexec/memreduct-zamak-helper)"
fi
chmod 755 "$(tpath /usr/libexec/memreduct-zamak-helper)"

# --- post-install verification (R8-R3 B7) ------------------------------------
# Every installed file must byte-equal its staged copy, with the exact
# owner/mode; both Polkit policies must bind their dedicated actions.
# ANY failure here leaves the transaction uncommitted -> full restore.
fail=0
# Test-only injections (sandbox prefix only): make one installed file wrong
# in content or mode, or force one specific verification to fail, so the
# fail -> restore path is exercised for every category.
test_tamper="${MEMREDUCT_ZAMAK_TEST_TAMPER_AFTER_INSTALL:-}"
test_tamper_mode="${MEMREDUCT_ZAMAK_TEST_TAMPER_MODE:-}"
test_fail_verify="${MEMREDUCT_ZAMAK_TEST_FAIL_VERIFY:-}"
if [[ -n "$prefix" && -n "$test_tamper" ]]; then printf 'tampered-by-test\n' > "$test_tamper"; fi
if [[ -n "$prefix" && -n "$test_tamper_mode" ]]; then chmod 666 "$test_tamper_mode"; fi
for ((i = 0; i < ${#plan_targets[@]}; i++)); do
    target="$(tpath "${plan_targets[i]}")"
    staged="$stage/${plan_staged[i]}"
    if [[ -n "$prefix" && "$test_fail_verify" == owner ]]; then
        echo 'SIMULATED VERIFICATION FAILURE: owner (test injection)' >&2
        fail=1
    fi
    if [[ -L "$target" || ! -f "$target" ]]; then
        echo "FAIL installed target missing or a symlink: $target" >&2
        fail=1
        continue
    fi
    if ! cmp -s "$staged" "$target"; then
        echo "FAIL installed file differs from the staged copy: $target" >&2
        fail=1
    fi
    owner="$(stat -c '%u:%g' -- "$target")"
    [[ "$owner" == "$expected_owner_value" ]] || {
        echo "FAIL installed owner is $owner, expected $expected_owner_value: $target" >&2
        fail=1
    }
    mode="$(stat -c '%a' -- "$target")"
    [[ "$mode" == "${plan_modes[i]}" ]] || {
        echo "FAIL installed mode is $mode, expected ${plan_modes[i]}: $target" >&2
        fail=1
    }
done
if [[ -n "$prefix" && "$test_fail_verify" == pkaction ]]; then
    echo 'SIMULATED VERIFICATION FAILURE: pkaction (test injection)' >&2
    fail=1
fi

if ((release_mode)); then
    # R11: the installed bytes must equal the accepted production-release
    # artifact, helper and policy recorded in its SHA-256 manifest.
    installed_gui_sha="$(sha256sum "$(tpath /usr/bin/memreduct-zamak)" | awk '{print $1}')"
    [[ "$installed_gui_sha" == "$release_gui_sha" ]] || {
        echo 'FAIL installed GUI SHA-256 differs from the accepted production-release artifact.' >&2
        fail=1
    }
    installed_helper_sha="$(sha256sum "$(tpath /usr/libexec/memreduct-zamak-helper)" | awk '{print $1}')"
    [[ "$installed_helper_sha" == "$release_helper_sha" ]] || {
        echo 'FAIL installed helper SHA-256 differs from the accepted production-release manifest.' >&2
        fail=1
    }
    installed_policy_sha="$(sha256sum "$(tpath /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy)" | awk '{print $1}')"
    [[ "$installed_policy_sha" == "$release_policy_sha" ]] || {
        echo 'FAIL installed policy SHA-256 differs from the accepted production-release manifest.' >&2
        fail=1
    }
    if command -v pkaction >/dev/null 2>&1; then
        if ! pkaction --action-id io.github.milchstrasse_endless10.memreduct.zamak.pagecache >/dev/null 2>&1; then
            echo 'FAIL Polkit does not report the page-cache action io.github.milchstrasse_endless10.memreduct.zamak.pagecache' >&2
            fail=1
        fi
    else
        echo 'WARN pkaction unavailable; installed policy was verified byte-wise only.' >&2
    fi
fi

if ((have_xproc)); then
    ws_t="$(tpath "$ws_policy_target")"
    xproc_t="$(tpath "$xproc_policy_target")"
    if ! cmp -s "$ws_policy_source" "$ws_t"; then
        echo 'FAIL installed workingset policy differs from the verified source.' >&2
        fail=1
    fi
    if ! grep -Fq "<annotate key=\"org.freedesktop.policykit.exec.path\">$ws_helper_target</annotate>" "$ws_t"; then
        echo 'FAIL installed workingset policy does not bind the dedicated action to the fixed helper.' >&2
        fail=1
    fi
    if ! cmp -s "$xproc_policy_source" "$xproc_t"; then
        echo 'FAIL installed cross-process policy differs from the verified source.' >&2
        fail=1
    fi
    if ! grep -Fq "<annotate key=\"org.freedesktop.policykit.exec.path\">$xproc_helper_target</annotate>" "$xproc_t"; then
        echo 'FAIL installed cross-process policy does not bind the dedicated action to the fixed helper.' >&2
        fail=1
    fi
    if command -v pkaction >/dev/null 2>&1; then
        if ! pkaction --action-id "$ws_action_id" >/dev/null 2>&1; then
            echo "FAIL Polkit does not report the dedicated action $ws_action_id" >&2
            fail=1
        fi
        if ! pkaction --action-id "$xproc_action_id" >/dev/null 2>&1; then
            echo "FAIL Polkit does not report the dedicated action $xproc_action_id" >&2
            fail=1
        fi
    else
        echo 'WARN pkaction unavailable; installed policies were verified byte-wise only.' >&2
    fi
else
    if ((release_mode)); then
        printf '%s\n' 'Production-release profile: experimental cross-process / workingset helpers are not installed (by design).'
    else
        echo 'WARN cross-process helper not built; cross-process reclaim will report "not installed"' >&2
    fi
fi
if command -v pkexec >/dev/null 2>&1; then
    pkexec --version >/dev/null 2>&1 || { echo 'FAIL pkexec is present but not runnable' >&2; fail=1; }
else
    echo 'WARN pkexec not found; install polkit before using Clean memory' >&2
fi
if ((fail)); then
    echo 'Installation verification failed.' >&2
    exit 1
fi

# R8-R4 (A): commit -- ONLY HERE, after every verification passed. The
# EXIT trap now keeps the backup instead of restoring it.
transaction_committed=1

if ((release_mode)); then
    printf '%s\n' 'Installed production-release. Run memreduct-zamak as a normal user (never sudo).'
    printf '%s\n' 'Clean page cache (entire machine) asks for authorization through Polkit for each request.'
else
    printf '%s\n' 'Installed. Run memreduct-zamak as a normal user (never sudo).'
    printf '%s\n' 'Clean memory asks for authorization through Polkit for each request.'
fi
