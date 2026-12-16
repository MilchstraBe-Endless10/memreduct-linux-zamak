#!/usr/bin/env bash
# R8-R3 (B8/B9), R8-R4 (A/B): standalone rollback — restore the EXACT
# pre-install state from a backup directory written by install-arch.sh.
#
# This is NOT uninstall-arch.sh: uninstall removes the product; rollback puts
# back whatever was on the machine before a specific install run (including
# restoring files the install replaced, and removing files that did not exist
# before it).
#
# A backup is DATA, never trusted: the manifest must validate (tab-separated,
# allowed targets only, well-formed fields) and every backed-up file must
# match sha256sums.txt before anything is restored. Every restored byte and
# mode is verified afterwards; any failure exits non-zero.
#
# Usage: rollback-arch.sh <backup-directory>
# Set MEMREDUCT_ZAMAK_INSTALL_PREFIX to roll back a sandboxed (test-prefix)
# install; production rollbacks must run as root with no prefix.
set -euo pipefail

if (($# != 1)); then
    printf 'Usage: %s <backup-directory>\n' "$0" >&2
    exit 2
fi
backup="$1"
prefix="${MEMREDUCT_ZAMAK_INSTALL_PREFIX:-}"
if [[ -n "$prefix" ]]; then
    [[ "$prefix" == /* ]] || { echo 'Test prefix must be an absolute path.' >&2; exit 2; }
    echo "WARN test install prefix active: $prefix (test-only; never for production)" >&2
fi
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tpath() { printf '%s' "$prefix$1"; }
running_as_root() { [[ -z "$prefix" ]] && (( $(id -u) == 0 )); }
source "$root/scripts/lib/install_transaction.sh"

# --- the backup itself must be trustworthy -----------------------------------
[[ -d "$backup" && ! -L "$backup" ]] || { echo "FAIL backup directory does not exist: $backup" >&2; exit 2; }
[[ -f "$backup/manifest.txt" && -f "$backup/sha256sums.txt" && -d "$backup/files" ]] || {
    echo "FAIL backup is incomplete (manifest.txt / sha256sums.txt / files/ all required): $backup" >&2
    exit 2
}
owner="$(stat -c '%u:%g' -- "$backup")"
mode="$(stat -c '%a' -- "$backup")"
if running_as_root; then
    [[ "$owner" == '0:0' && "$mode" == '700' ]] || {
        echo "FAIL backup directory owner/mode is $owner $mode, expected 0:0 700; refusing to trust it." >&2
        exit 2
    }
else
    [[ "$mode" == '700' ]] || {
        echo "FAIL backup directory mode is $mode, expected 700; refusing to trust it." >&2
        exit 2
    }
fi
if [[ -s "$backup/sha256sums.txt" ]]; then
    (cd "$backup/files" && sha256sum -c ../sha256sums.txt >/dev/null) || {
        echo "FAIL backup file hashes do not match sha256sums.txt; refusing to roll back from a corrupt backup: $backup" >&2
        exit 2
    }
fi

# The allowed-target whitelist is the authoritative install manifest.
allowed_targets_file="$(mktemp)"
trap 'rm -f -- "$allowed_targets_file"' EXIT
bash "$root/scripts/uninstall-arch.sh" --manifest > "$allowed_targets_file"
[[ -s "$allowed_targets_file" ]] || { echo 'FAIL could not read the allowed install targets.' >&2; exit 2; }

# R8-R4 (B): manifest is data, never trusted — validate every line before
# acting on it (tab-separated, allowed targets, well-formed fields).
transaction_validate_manifest "$backup/manifest.txt" "$allowed_targets_file" || {
    echo 'FAIL backup manifest failed validation; refusing to roll back from it.' >&2
    exit 2
}

# R8-R4 (B): serialise with any concurrent install/rollback transaction.
lock_root="$(dirname "$backup")"
transaction_lock "$lock_root/.install-lock" || exit 1

# --- restore -------------------------------------------------------------------
fail=0
count=0
while IFS="	" read -r existed target oowner omode osha; do
    [[ -n "$target" ]] || continue
    t="$(tpath "$target")"
    if [[ "$existed" == existed ]]; then
        file="$backup/files/$(basename "$target")"
        if [[ ! -f "$file" || -L "$file" ]]; then
            echo "FAIL backup file missing: $file" >&2
            fail=1
            continue
        fi
        if [[ -L "$t" || -L "${t%/*}" ]]; then
            echo "FAIL refusing to restore over a symlink: $t" >&2
            fail=1
            continue
        fi
        if ! install -m "$omode" -- "$file" "$t"; then
            echo "FAIL could not restore $t" >&2
            fail=1
            continue
        fi
        if running_as_root; then
            chown "$oowner" -- "$t" || { echo "FAIL could not restore owner on $t" >&2; fail=1; }
        fi
        actual="$(sha256sum -- "$t" | awk '{print $1}')"
        [[ "$actual" == "$osha" ]] || { echo "FAIL restored file differs from its backup: $t" >&2; fail=1; }
        rmode="$(stat -c '%a' -- "$t")"
        [[ "$rmode" == "$omode" ]] || { echo "FAIL restored mode is $rmode, expected $omode: $t" >&2; fail=1; }
    else
        rm -f -- "$t"
        if [[ -e "$t" ]]; then
            echo "FAIL could not remove a file that did not exist before install: $t" >&2
            fail=1
        fi
    fi
    count=$((count + 1))
done < "$backup/manifest.txt"

if ((fail)); then
    echo "ROLLBACK FAILED after $count target(s): the system may differ from the pre-install state." >&2
    echo "Backup location: $backup" >&2
    exit 1
fi
printf 'Rollback complete: %d target(s) restored to their exact pre-install state.\n' "$count"
