# Mem Reduct Zamak v0.4.0-beta.2 — Install, Upgrade, Rollback and Uninstall

This bundle contains the accepted `production-release` artifacts. Nothing is compiled here. The installer scripts live in the repository at the matching tag `v0.4.0-beta.2`.

## Bundle contents

| File | Installed as |
|---|---|
| `memreduct-zamak-production-release` | `/usr/bin/memreduct-zamak` |
| `memreduct-zamak-helper` | `/usr/libexec/memreduct-zamak-helper` |
| `io.github.milchstrasse_endless10.memreduct.zamak.policy` | `/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy` |
| `memreduct-zamak.desktop` | `/usr/share/applications/memreduct-zamak.desktop` |
| `LICENSE` | `/usr/share/licenses/memreduct-zamak/LICENSE` |
| `THIRD-PARTY-NOTICES.md` | `/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md` |

Also in the bundle: `production-release-sha256.txt` (accepted SHA-256 of the GUI, helper and policy), `SHA256SUMS` (every file in the bundle), `INSTALL.md` (this file), `RELEASE-NOTES.en.md`, `RELEASE-NOTES.zh-CN.md`.

## Requirements

- Arch Linux x86_64. No other architecture has been built or tested.
- GTK 3 and Polkit (`pkexec`, `pkaction`).
- Optional: `libayatana-appindicator` for the StatusNotifierItem tray icon.
- A running Polkit authentication agent for the manual M0 page-cache action.
- Never run the GUI as root.

## 1. Verify the download

```bash
sha256sum -c memreduct-zamak-0.4.0-beta.2-x86_64.tar.gz.sha256
tar -xzf memreduct-zamak-0.4.0-beta.2-x86_64.tar.gz
cd memreduct-zamak-0.4.0-beta.2-x86_64
sha256sum -c SHA256SUMS
sha256sum -c production-release-sha256.txt
```

The tarball SHA-256 is published next to the tarball as `.sha256` and on the GitHub Release page. `production-release-sha256.txt` must print three `OK` lines.

## 2. Get the installer scripts

```bash
git clone --branch v0.4.0-beta.2 --depth 1 \
  https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak.git
cd memreduct-linux-zamak
```

## 3. Preflight (no root, writes nothing)

```bash
bash scripts/install-arch.sh --check-production-release \
  /path/to/memreduct-zamak-0.4.0-beta.2-x86_64/memreduct-zamak-production-release
```

Expected summary line:

```
Production-release preflight passed: profile=production-release pagecache_gate=enabled crossproc_gate=disabled advise_gate=disabled workingset_gate=disabled anon_policy=opt_in anon_default=off anon_runtime_ready=yes no_test_hooks=true gui_sha256=1edea555ea881c5ecc0bd02faaed42d93143fa0f7a551c39853a8fc090d71b99 helper_sha256=00d0debcdd8204eeeedabdbbca2a7d0236da3acdf7e8d182c130bc2574f34e68 policy_sha256=1f4eced31a2c8da2fb9f67f7af3c5c8e518d95f8138ad7441f43396a5394b029 install=not_run
```

The preflight proves the profile from the ELF itself (gate bodies by disassembly, required feature symbols, no test hooks) and binds the GUI, helper and policy to `production-release-sha256.txt`.

## 4. Install or upgrade

```bash
sudo bash scripts/install-arch.sh --production-release \
  /path/to/memreduct-zamak-0.4.0-beta.2-x86_64/memreduct-zamak-production-release
```

- Installs exactly the six files listed above. The experimental cross-process and workingset helpers and policies are not installed.
- Every existing target is backed up first to `/var/lib/memreduct-zamak-backup/<timestamp>/` (root-owned, mode 0700) with a manifest and checksums. A failure during installation restores the pre-install state automatically.
- Upgrading is the same command with the new bundle: the previous files are backed up to a new timestamped directory.
- Your preferences in `~/.config/memreduct-zamak/` are never touched.
- Start the app as your normal user: `memreduct-zamak`, or the desktop entry **Mem Reduct**.

## 5. Rollback

```bash
ls /var/lib/memreduct-zamak-backup/
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<timestamp>
```

Rollback restores all six targets to their exact pre-install state; targets that did not exist before are removed. Keep the backup directory until you have checked the restored installation.

## 6. Uninstall

```bash
sudo bash scripts/uninstall-arch.sh
```

Removes the six installed files (and the experimental helper/policy paths if present). It keeps `/var/lib/memreduct-zamak-backup/` and `~/.config/memreduct-zamak/`.

## 7. Alternative: build a package with `PKGBUILD.release`

```bash
cd packaging
makepkg -p PKGBUILD.release
sudo pacman -U memreduct-zamak-0.4.0beta2-1-x86_64.pkg.tar.zst
```

`PKGBUILD.release` downloads the release tarball, verifies its pinned SHA-256 and installs the same six files; it compiles nothing. `packaging/PKGBUILD` is the separate DRAFT source-build recipe and is not used for this release.

## 8. First run and the manual M0 action

- The main window shows physical memory, swap and ZRAM (read-only). **Clean memory → balanced clean** is file-first and only touches the applications you include in the scope.
- **Manual M0**: Clean menu → `Manual: clean page cache — ENTIRE MACHINE, all users (needs authorization)` → confirmation dialog → Polkit authentication → the helper runs `drop_caches=1`.
- M0 is manual and whole-machine. It is not automatic and not part of balanced clean. Dropping clean page cache lowers `Cached`; it does not promise net free physical memory, and `MemAvailable` may not rise.
- Automatic cleaning rules are off by default. When enabled, only the verified file-first path can run.
- PAGEOUT (M1), scope-slab and global slab reclaim are not enabled in this release.

## 9. Known limitations

- Only Arch Linux x86_64 on Hyprland/Wayland (Omarchy) has been verified end to end; other desktops are untested.
- Tray icon visibility depends on the desktop's StatusNotifierItem host and bar layout.
- Shift+Tab reverse navigation, global hotkeys, autostart, minimize-to-tray and update checks are not implemented.
- Real application cooperative reclaim is not supported in this release.
- Not an official Henry++ release; full-page pixel identity with Windows Mem Reduct 3.5.2 is NOT PASS.

---

# 中文说明

本发布包包含已验收的 `production-release` 产物，不在此处编译。安装脚本位于仓库的 `v0.4.0-beta.2` tag。

## 1. 校验下载

```bash
sha256sum -c memreduct-zamak-0.4.0-beta.2-x86_64.tar.gz.sha256
tar -xzf memreduct-zamak-0.4.0-beta.2-x86_64.tar.gz
cd memreduct-zamak-0.4.0-beta.2-x86_64
sha256sum -c SHA256SUMS
sha256sum -c production-release-sha256.txt
```

## 2. 获取安装脚本并预检查（不需要 root，不写系统路径）

```bash
git clone --branch v0.4.0-beta.2 --depth 1 \
  https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak.git
cd memreduct-linux-zamak
bash scripts/install-arch.sh --check-production-release \
  /path/to/memreduct-zamak-0.4.0-beta.2-x86_64/memreduct-zamak-production-release
```

## 3. 安装或升级

```bash
sudo bash scripts/install-arch.sh --production-release \
  /path/to/memreduct-zamak-0.4.0-beta.2-x86_64/memreduct-zamak-production-release
```

- 只安装 6 个目标：`/usr/bin/memreduct-zamak`、`/usr/libexec/memreduct-zamak-helper`、`/usr/share/applications/memreduct-zamak.desktop`、`/usr/share/licenses/memreduct-zamak/LICENSE`、`/usr/share/doc/memreduct-zamak/THIRD-PARTY-NOTICES.md`、`/usr/share/polkit-1/actions/io.github.milchstrasse_endless10.memreduct.zamak.policy`；不安装实验性的 crossproc / workingset 组件。
- 写入前把现有目标备份到 `/var/lib/memreduct-zamak-backup/<timestamp>/`（root 所有，0700）；安装中途失败会自动恢复安装前状态。
- 升级使用同一条命令指向新发布包，旧文件会备份到新的时间戳目录。
- 不会改动 `~/.config/memreduct-zamak/` 中的用户配置。
- 以普通用户运行 `memreduct-zamak` 或桌面入口 **Mem Reduct**，不要用 root 运行 GUI。

## 4. 回滚

```bash
ls /var/lib/memreduct-zamak-backup/
sudo bash scripts/rollback-arch.sh /var/lib/memreduct-zamak-backup/<timestamp>
```

回滚把 6 个目标恢复到安装前的精确状态（安装前不存在的目标会被删除）。确认恢复后的安装可用之前，不要删除备份目录。

## 5. 卸载

```bash
sudo bash scripts/uninstall-arch.sh
```

删除已安装的 6 个文件（以及若存在的实验性 helper/policy 路径）；保留 `/var/lib/memreduct-zamak-backup/` 与 `~/.config/memreduct-zamak/`。

## 6. 使用 `PKGBUILD.release` 打包（可选）

```bash
cd packaging
makepkg -p PKGBUILD.release
sudo pacman -U memreduct-zamak-0.4.0beta2-1-x86_64.pkg.tar.zst
```

`PKGBUILD.release` 下载发布 tarball、校验固定的 SHA-256 并安装同样的 6 个文件，不编译任何东西。`packaging/PKGBUILD` 是独立的 DRAFT 源码构建配方，不用于本次发布。

## 7. 首次运行与手动 M0

- 主窗显示物理内存、交换与 ZRAM（只读）。**Clean memory → 均衡清理** 为 file-first，只作用于用户纳入 scope 的应用。
- **手动 M0**：清理菜单 → `Manual: clean page cache — ENTIRE MACHINE, all users (needs authorization)` → 确认框 → Polkit 认证 → helper 执行 `drop_caches=1`。
- M0 是手动、整机动作，不属于自动清理或均衡清理。回收干净页缓存会降低 `Cached`，不承诺整机净物理内存释放，`MemAvailable` 未必上升。
- 自动清理规则默认关闭；开启后只允许走已验证的 file-first 路径。
- 本版不启用 PAGEOUT（M1）、scope-slab 与全局 slab 回收。
