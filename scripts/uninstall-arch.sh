#!/usr/bin/env bash
# Remove every file install-arch.sh places, including the Polkit action.
#
# F-07 parity: the path list below is the same list install-arch.sh --manifest
# prints. tests/test_install_uninstall_package.py compares them, so a file added
# to the installer cannot be silently orphaned here. Removing the binary is the
# product's job; deleting ~/.config/memreduct-zamak is not (see the parity test).
set -euo pipefail

manifest_only=0
if (($#)) && [[ "$1" == '--manifest' ]]; then
    (($# == 1)) || { printf 'Usage: %s [--manifest]\n' "$0" >&2; exit 2; }
    manifest_only=1
fi

manifest_targets() {
    printf '%s\n' \
        /usr/bin/memreduct-zamak \
        /usr/libexec/memreduct-zamak-helper \
        /usr/libexec/memreduct-zamak-crossproc-helper \
        /usr/libexec/memreduct-zamak-workingset-helper \
        /usr/local/bin/memreduct-zamak-workingset-helper \
        /usr/share/applications/memreduct-zamak.desktop \
        /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy \
        /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.crossproc.policy \
        /usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.workingset.policy \
        /usr/share/licenses/memreduct-zamak/LICENSE \
        /usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md
}
if ((manifest_only)); then
    manifest_targets
    exit 0
fi

# R8-R3 (B): uninstall removes the product; it is NOT the rollback path.
# Backup directories under /var/lib/memreduct-zamak-backup are deliberately
# kept — they are the only evidence of the pre-install state and belong to
# scripts/rollback-arch.sh.
#
# A removal list and a manifest that disagree is the bug this pair exists to
# prevent, so the removal list is derived from the same function.
mapfile -t targets < <(manifest_targets)
rm -f -- "${targets[@]}"
rmdir --ignore-fail-on-non-empty /usr/share/licenses/memreduct-zamak \
    /usr/share/doc/memreduct-zamak 2>/dev/null || true
printf '%s\n' 'Removed Mem Reduct Zamak files, including its Polkit action.'
