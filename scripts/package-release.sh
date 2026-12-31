#!/usr/bin/env bash
# Assemble the self-contained release bundle and a reproducible tarball from
# the accepted production-release artifacts.
#
# The bundle is the only thing a release ships: GUI, page-cache helper, Polkit
# policy, the accepted SHA-256 manifest, desktop entry, license, third-party
# notices, install/upgrade/uninstall/rollback instructions and both release
# notes. Nothing is compiled here and no system path is touched; the output
# stays under --out (default artifacts/release-prep/release).
#
# The tarball is byte-reproducible: fixed member order, mtime 0, owner 0:0,
# numeric owner and gzip -n. Re-running the script on the same artifacts and
# the same tree yields the same SHA-256, which is the value pinned in
# packaging/PKGBUILD.release.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

version='0.4.0-beta.2'
artifacts="$root/artifacts/release/production-release"
out="$root/artifacts/release-prep/release"

usage() {
    printf 'Usage: %s [--version VERSION] [--artifacts DIR] [--out DIR]\n' "$0" >&2
    exit 2
}
while (($#)); do
    case "$1" in
        --version) (($# >= 2)) || usage; version="$2"; shift 2 ;;
        --artifacts) (($# >= 2)) || usage; artifacts="$2"; shift 2 ;;
        --out) (($# >= 2)) || usage; out="$2"; shift 2 ;;
        *) usage ;;
    esac
done

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || {
    echo "Invalid version: $version" >&2
    exit 2
}
[[ -d "$artifacts" ]] || { echo "Artifact directory missing: $artifacts" >&2; exit 1; }
artifacts="$(cd "$artifacts" && pwd)"
mkdir -p "$out"
out="$(cd "$out" && pwd)"

gui="$artifacts/memreduct-zamak-production-release"
helper="$artifacts/memreduct-zamak-helper"
policy="$artifacts/io.github.milchstrasse_endless10.memreduct.zamak.policy"
manifest="$artifacts/production-release-sha256.txt"
for f in "$gui" "$helper" "$policy" "$manifest"; do
    [[ -f "$f" && ! -L "$f" ]] || { echo "Missing production-release artifact: $f" >&2; exit 1; }
done

# 1. The accepted manifest must match the three artifacts byte for byte.
(cd "$artifacts" && sha256sum -c production-release-sha256.txt) || {
    echo 'production-release-sha256.txt verification failed.' >&2
    exit 1
}

# 2. The installer preflight proves the profile from the ELF itself: gate
#    bodies by disassembly, required feature symbols, no test hooks, and the
#    GUI/helper/policy bound to the accepted manifest.
bash "$root/scripts/install-arch.sh" --check-production-release "$gui"

# 3. Every release input must exist before anything is assembled.
zh_notes="$root/docs/release-notes/v$version.zh-CN.md"
en_notes="$root/docs/release-notes/v$version.en.md"
desktop="$root/packaging/memreduct-zamak.desktop"
install_doc="$root/packaging/RELEASE-INSTALL.md"
license="$root/LICENSE"
notices="$root/THIRD-PARTY-NOTICES.md"
for f in "$zh_notes" "$en_notes" "$desktop" "$install_doc" "$license" "$notices"; do
    [[ -f "$f" ]] || { echo "Missing release input: $f" >&2; exit 1; }
done

bundle_name="memreduct-zamak-$version-x86_64"
bundle="$out/$bundle_name"
tarball="$out/$bundle_name.tar.gz"
rm -rf "$bundle" "$tarball" "$tarball.sha256"
mkdir -p "$bundle"

install -m 0755 "$gui" "$bundle/memreduct-zamak-production-release"
install -m 0755 "$helper" "$bundle/memreduct-zamak-helper"
install -m 0644 "$policy" "$bundle/io.github.milchstrasse_endless10.memreduct.zamak.policy"
install -m 0644 "$manifest" "$bundle/production-release-sha256.txt"
install -m 0644 "$desktop" "$bundle/memreduct-zamak.desktop"
install -m 0644 "$license" "$bundle/LICENSE"
install -m 0644 "$notices" "$bundle/THIRD-PARTY-NOTICES.md"
install -m 0644 "$install_doc" "$bundle/INSTALL.md"
install -m 0644 "$zh_notes" "$bundle/RELEASE-NOTES.zh-CN.md"
install -m 0644 "$en_notes" "$bundle/RELEASE-NOTES.en.md"

# 4. Bundle checksum list: sorted relative names, no self entry.
(
    cd "$bundle"
    LC_ALL=C ls -1 | LC_ALL=C sort | while IFS= read -r name; do
        [[ "$name" == SHA256SUMS ]] && continue
        sha256sum "$name"
    done > SHA256SUMS
)
chmod 0755 "$bundle"
chmod 0644 "$bundle/SHA256SUMS"
(cd "$bundle" && sha256sum -c SHA256SUMS)

# 5. Reproducible tarball: fixed order, mtime, owner, numeric owner, no gzip
#    timestamp or name.
tar --sort=name --mtime='@0' --owner=0 --group=0 --numeric-owner \
    --format=gnu -C "$out" -cf - "$bundle_name" | gzip -n -9 > "$tarball"
(cd "$out" && sha256sum "$bundle_name.tar.gz" > "$bundle_name.tar.gz.sha256")

# 6. Prove the tarball itself: extract to a scratch directory under --out and
#    re-run both checksums and the installer preflight on the extracted bytes.
verify_dir="$out/.verify-$$"
trap 'rm -rf "$verify_dir"' EXIT
mkdir -p "$verify_dir"
tar -xzf "$tarball" -C "$verify_dir"
(
    cd "$verify_dir/$bundle_name"
    sha256sum -c SHA256SUMS
    sha256sum -c production-release-sha256.txt
)
bash "$root/scripts/install-arch.sh" --check-production-release \
    "$verify_dir/$bundle_name/memreduct-zamak-production-release"
rm -rf "$verify_dir"
trap - EXIT

tarball_sha="$(sha256sum "$tarball" | awk '{print $1}')"
printf 'Release bundle: %s\n' "$bundle"
printf 'Release tarball: %s\n' "$tarball"
printf 'Release tarball SHA-256: %s\n' "$tarball_sha"
printf 'Bundle contents:\n'
(cd "$bundle" && LC_ALL=C ls -1 | LC_ALL=C sort | sed 's/^/  /')
