#!/usr/bin/env bash
# Install Mem Reduct Zamak: the GUI stays unprivileged, one root-owned helper
# and one Polkit action are the only privileged surface.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

candidate_gui=''
candidate_mode=0
preflight_only=0
# F-07: --manifest prints exactly the absolute paths this script would write and
# exits before anything is installed. It runs no install(1) and needs no root.
# tests/test_install_uninstall_package.py compares that list with the shippable
# file list, so "what the package declares" and "what the script writes" cannot
# drift apart without a test going red.
manifest_only=0
usage() {
    printf 'Usage: %s [--manifest | --m0-m1-candidate ABSOLUTE_GUI_PATH | --check-m0-m1-candidate ABSOLUTE_GUI_PATH]\n' "$0" >&2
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

helper_source='build/memreduct-zamak-helper'
policy_source='packaging/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy'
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
if ((!manifest_only)); then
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
if ((!manifest_only)) && [[ -e "$xproc_helper_source" || -e "$xproc_policy_source" ]]; then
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

verify_system_directory() {
    local directory="$1" owner mode permissions
    [[ -d "$directory" && ! -L "$directory" ]] || {
        echo "FAIL system directory is missing or a symlink: $directory" >&2
        return 1
    }
    owner="$(stat -c '%u:%g' -- "$directory")"
    [[ "$owner" == '0:0' ]] || {
        echo "FAIL system directory owner is $owner, expected 0:0: $directory" >&2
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
        [[ "$owner" == '0:0' && "$mode" == "$expected_mode" ]] || {
            echo "FAIL existing privileged target has unexpected owner/mode: $target ($owner $mode)" >&2
            return 1
        }
    fi
}

if ((have_xproc)) && ((preflight_only == 0)); then
    for directory in /usr /usr/libexec /usr/local/bin /usr/share /usr/share/polkit-1 /usr/share/polkit-1/actions; do
        verify_system_directory "$directory"
    done
    verify_existing_target "$xproc_helper_target" '755'
    verify_existing_target "$xproc_policy_target" '644'
    verify_existing_target "$ws_helper_target" '755'
fi

if ((candidate_mode == 0)) && ((!manifest_only)); then
    mapfile -t candidates < <(find build -maxdepth 1 -type f -name 'memreduct_zamak-[0-9a-f]*' -perm /111 | sort)
    ((${#candidates[@]})) || { echo 'Zamak GUI binary not found in build/' >&2; exit 1; }
    if ((${#candidates[@]} > 1)); then
        echo 'Multiple Zamak GUI binaries found. Select a profile or rebuild in a clean tree.' >&2
        exit 1
    fi
    bin="${candidates[0]}"
fi
if ((preflight_only)); then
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
trap 'rm -rf -- "$stage"' EXIT

echo "Installing native GUI: $bin"
install -m 0755 -D "$bin" "$stage/memreduct-zamak"
install -m 0755 -D "$helper_source" "$stage/memreduct-zamak-helper"
install -m 0644 -D packaging/memreduct-zamak.desktop "$stage/memreduct-zamak.desktop"
install -m 0644 -D LICENSE "$stage/LICENSE"
install -m 0644 -D THIRD-PARTY-NOTICES.md "$stage/THIRD-PARTY-NOTICES.md"
install -m 0644 -D "$policy_source" "$stage/memreduct-zamak.policy"

# The helper is the only root-executed file: force root:root 0755 explicitly
# rather than inheriting whatever the build directory holds.
chown 0:0 "$stage/memreduct-zamak-helper"
chmod 0755 "$stage/memreduct-zamak-helper"

install -m 0755 -D "$stage/memreduct-zamak" /usr/bin/memreduct-zamak
install -m 0755 -D "$stage/memreduct-zamak-helper" /usr/libexec/memreduct-zamak-helper
install -m 0644 -D "$stage/memreduct-zamak.desktop" /usr/share/applications/memreduct-zamak.desktop
install -m 0644 -D "$stage/LICENSE" /usr/share/licenses/memreduct-zamak/LICENSE
install -m 0644 -D "$stage/THIRD-PARTY-NOTICES.md" /usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md
install -m 0644 -D "$stage/memreduct-zamak.policy" \
    /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy

if ((have_xproc)); then
    install -m 0755 -D "$xproc_helper_source" "$stage/memreduct-zamak-crossproc-helper"
    install -m 0644 -D "$xproc_policy_source" "$stage/memreduct-zamak-crossproc.policy"
    chown 0:0 "$stage/memreduct-zamak-crossproc-helper"
    chmod 0755 "$stage/memreduct-zamak-crossproc-helper"
    install -m 0755 -D "$stage/memreduct-zamak-crossproc-helper" "$xproc_helper_target"
    install -m 0644 -D "$stage/memreduct-zamak-crossproc.policy" \
        "$xproc_policy_target"
fi

if ((have_xproc)); then
    install -m 0755 -D "$ws_helper_source" "$stage/memreduct-zamak-workingset-helper"
    chown 0:0 "$stage/memreduct-zamak-workingset-helper"
    chmod 0755 "$stage/memreduct-zamak-workingset-helper"
    install -m 0755 -D "$stage/memreduct-zamak-workingset-helper" "$ws_helper_target"
    install -m 0644 -D "$ws_policy_source" "$stage/memreduct-zamak-workingset.policy"
    install -m 0644 -D "$stage/memreduct-zamak-workingset.policy" "$ws_policy_target"
fi

# Re-assert ownership/permissions on the installed helpers: install(1) is not a
# security boundary, and a wrong owner would let a normal user swap the binary.
chown 0:0 /usr/libexec/memreduct-zamak-helper
chmod 0755 /usr/libexec/memreduct-zamak-helper
chown 0:0 /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy
chmod 0644 /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy
if ((have_xproc)); then
    chown 0:0 "$xproc_helper_target"
    chmod 0755 "$xproc_helper_target"
    chown 0:0 "$xproc_policy_target"
    chmod 0644 "$xproc_policy_target"
fi

# Verify the privileged surface before declaring success.
fail=0
owner="$(stat -c '%u:%g' /usr/libexec/memreduct-zamak-helper)"
[[ "$owner" == '0:0' ]] || { echo "FAIL helper owner is $owner, expected 0:0" >&2; fail=1; }
mode="$(stat -c '%a' /usr/libexec/memreduct-zamak-helper)"
[[ "$mode" == '755' ]] || { echo "FAIL helper mode is $mode, expected 755" >&2; fail=1; }
if find /usr/libexec /usr/bin -maxdepth 1 -name 'memreduct-zamak-helper' -type l | grep -q .; then
    echo 'FAIL helper path is a symlink' >&2; fail=1
fi
if ((have_xproc)); then
    xowner="$(stat -c '%u:%g' "$xproc_helper_target")"
    [[ "$xowner" == '0:0' ]] || { echo "FAIL crossproc helper owner is $xowner, expected 0:0" >&2; fail=1; }
    xmode="$(stat -c '%a' "$xproc_helper_target")"
    [[ "$xmode" == '755' ]] || { echo "FAIL crossproc helper mode is $xmode, expected 755" >&2; fail=1; }
    xpolicy_owner="$(stat -c '%u:%g' "$xproc_policy_target")"
    [[ "$xpolicy_owner" == '0:0' ]] || { echo "FAIL crossproc policy owner is $xpolicy_owner, expected 0:0" >&2; fail=1; }
    xpolicy_mode="$(stat -c '%a' "$xproc_policy_target")"
    [[ "$xpolicy_mode" == '644' ]] || { echo "FAIL crossproc policy mode is $xpolicy_mode, expected 644" >&2; fail=1; }
    wsowner="$(stat -c '%u:%g' "$ws_helper_target")"
    [[ "$wsowner" == '0:0' ]] || { echo "FAIL workingset helper owner is $wsowner, expected 0:0" >&2; fail=1; }
    wsmode="$(stat -c '%a' "$ws_helper_target")"
    [[ "$wsmode" == '755' ]] || { echo "FAIL workingset helper mode is $wsmode, expected 755" >&2; fail=1; }
    if [[ -L "$xproc_helper_target" || -L "$xproc_policy_target" || -L "$ws_helper_target" ]]; then
        echo 'FAIL crossproc/workingset helper path is a symlink' >&2; fail=1
    fi
    if ! cmp -s "$xproc_policy_source" "$xproc_policy_target"; then
        echo 'FAIL installed cross-process policy differs from the verified source.' >&2
        fail=1
    fi
    if ! grep -Eq "^[[:space:]]*<action id=\"$xproc_action_id\">[[:space:]]*$" \
        "$xproc_policy_target" ||
       ! grep -Fq "<annotate key=\"org.freedesktop.policykit.exec.path\">$xproc_helper_target</annotate>" \
        "$xproc_policy_target"; then
        echo 'FAIL installed cross-process policy does not bind the dedicated action to the fixed helper.' >&2
        fail=1
    fi
    if ! pkaction --action-id "$xproc_action_id" >/dev/null 2>&1; then
        echo "FAIL Polkit does not report the dedicated action $xproc_action_id" >&2
        fail=1
    fi
    # R8-R1 (A6): the workingset policy gets the same verification — the
    # installed file must equal the reviewed source and must bind the
    # dedicated action to the workingset helper's exact path.
    wsowner="$(stat -c '%u:%g' "$ws_policy_target")"
    [[ "$wsowner" == '0:0' ]] || { echo "FAIL workingset policy owner is $wsowner, expected 0:0" >&2; fail=1; }
    wsmode="$(stat -c '%a' "$ws_policy_target")"
    [[ "$wsmode" == '644' ]] || { echo "FAIL workingset policy mode is $wsmode, expected 644" >&2; fail=1; }
    if ! cmp -s "$ws_policy_source" "$ws_policy_target"; then
        echo 'FAIL installed workingset policy differs from the verified source.' >&2
        fail=1
    fi
    if ! pkaction --action-id "$ws_action_id" >/dev/null 2>&1; then
        echo "FAIL Polkit does not report the dedicated action $ws_action_id" >&2
        fail=1
    fi
else
    echo 'WARN cross-process helper not built; cross-process reclaim will report "not installed"' >&2
fi
if command -v pkexec >/dev/null 2>&1; then
    pkexec --version >/dev/null 2>&1 || { echo 'FAIL pkexec is present but not runnable' >&2; fail=1; }
else
    echo 'WARN pkexec not found; install polkit before using Clean memory' >&2
fi
((fail == 0)) || { echo 'Installation verification failed.' >&2; exit 1; }

printf '%s\n' 'Installed. Run memreduct-zamak as a normal user (never sudo).'
printf '%s\n' 'Clean memory asks for authorization through Polkit for each request.'
