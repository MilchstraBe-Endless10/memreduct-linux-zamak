# shellcheck shell=bash
# R8-R4 (A/B): shared transaction machinery for install-arch.sh and
# rollback-arch.sh. One implementation of manifest trust validation, the
# allowed-target whitelist, the concurrency lock and the restore loop, so the
# install-time EXIT-trap restore and the standalone rollback can never drift
# apart.
#
# Callers must define BEFORE sourcing:
#   prefix            test sandbox prefix, "" for a real install
#   tpath()           logical target -> prefixed path
#   running_as_root() true when a real root install
# Callers must provide the ALLOWED-TARGET list as a file (one absolute path
# per line); the authoritative source is `uninstall-arch.sh --manifest`.

transaction_fail() {
    printf 'FAIL %s\n' "$1" >&2
}

# Validate one manifest against the allowed-target file. A manifest is data,
# never trust: every line must be tab-separated, name an allowed target, and
# carry well-formed owner/mode/sha fields consistent with its state.
transaction_validate_manifest() {
    local manifest="$1" allowed="$2" rc=0
    local existed target owner mode sha
    [[ -f "$manifest" && -s "$manifest" ]] || {
        transaction_fail "manifest missing or empty: $manifest"
        return 1
    }
    while IFS="	" read -r existed target owner mode sha; do
        if [[ -z "$target" ]]; then
            transaction_fail "manifest line is not tab-separated: $existed"
            rc=1
            continue
        fi
        if ! printf '%s\n' "$target" | grep -Fqx -f "$allowed" >/dev/null 2>&1; then
            transaction_fail "manifest names a target outside the allowed install set: $target"
            rc=1
            continue
        fi
        case "$target" in
            *..*|*'"'*|*"'"*|*\;*|*\`*|*\$*)
                transaction_fail "manifest target contains forbidden characters: $target"
                rc=1
                continue
                ;;
        esac
        case "$existed" in
            existed|absent) ;;
            *) transaction_fail "manifest state must be existed|absent: $existed"; rc=1; continue ;;
        esac
        if [[ "$owner" =~ ^[0-9]+:[0-9]+$ ]]; then :;
        elif [[ "$existed" == absent && "$owner" == - ]]; then :;
        else transaction_fail "manifest owner field invalid: $owner"; rc=1; fi
        if [[ "$mode" =~ ^[0-7]{3}$ ]]; then :;
        elif [[ "$existed" == absent && "$mode" == - ]]; then :;
        else transaction_fail "manifest mode field invalid: $mode"; rc=1; fi
        if [[ "$sha" =~ ^[0-9a-f]{64}$ ]]; then :;
        elif [[ "$existed" == absent && "$sha" == - ]]; then :;
        else transaction_fail "manifest sha field invalid: $sha"; rc=1; fi
        if [[ "$existed" == existed ]]; then
            case "$owner,$mode,$sha" in
                *-*) transaction_fail "existed entry with a placeholder field: $target"; rc=1 ;;
            esac
        fi
    done < "$manifest"
    return "$rc"
}

# Restore the exact pre-install state recorded in a backup directory.
# Every restored byte and mode is verified; any failure is reported and
# makes the caller exit non-zero — never a silent partial restore.
transaction_restore() {
    local backup="$1" allowed="$2" rc=0
    local existed target owner mode sha base file actual tdir
    transaction_validate_manifest "$backup/manifest.txt" "$allowed" || return 1
    while IFS="	" read -r existed target owner mode sha; do
        target="$(tpath "$target")"
        tdir="${target%/*}"
        if [[ -L "$target" || -L "$tdir" ]]; then
            transaction_fail "refusing to restore over a symlink: $target"
            rc=1
            continue
        fi
        if [[ "$existed" == existed ]]; then
            base="$(basename "$target")"
            file="$backup/files/$base"
            if [[ ! -f "$file" || -L "$file" ]]; then
                transaction_fail "backup file missing during restore: $file"
                rc=1
                continue
            fi
            if ! install -m "$mode" -- "$file" "$target"; then
                transaction_fail "could not restore $target"
                rc=1
                continue
            fi
            if running_as_root; then
                chown "$owner" -- "$target" || { transaction_fail "could not restore owner on $target"; rc=1; }
            fi
            actual="$(sha256sum -- "$target" | awk '{print $1}')"
            [[ "$actual" == "$sha" ]] || {
                transaction_fail "restored file differs from its backup: $target"
                rc=1
            }
        else
            rm -f -- "$target"
            [[ ! -e "$target" ]] || {
                transaction_fail "could not remove a file that did not exist before install: $target"
                rc=1
            }
        fi
    done < "$backup/manifest.txt"
    if ((rc)); then
        transaction_fail "restore incomplete; the system may differ from the pre-install state."
        transaction_fail "Backup location: $backup"
        transaction_fail "Manual recovery: sudo bash scripts/rollback-arch.sh $backup"
    fi
    return "$rc"
}

# Serialise install/rollback transactions: the lock is held from before the
# backup is created until the transaction ends (fd 9 lives for the process).
transaction_lock() {
    local lock="$1"
    command -v flock >/dev/null 2>&1 || {
        transaction_fail "flock is required to serialise install/rollback transactions"
        return 1
    }
    eval "exec 9>>\"$lock\"" || { transaction_fail "cannot open lock file: $lock"; return 1; }
    flock -n 9 || {
        transaction_fail "another install or rollback transaction is active (lock: $lock)"
        return 1
    }
}
