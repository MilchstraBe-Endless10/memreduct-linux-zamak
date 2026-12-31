# Changelog

## v0.3.0-beta.1 — first public beta (2026-12-27)
- Ship the accepted `production-release` build: page-cache gate enabled, cross-process / advise / workingset gates disabled, production runtime with no CI or test hooks.
- Balanced clean (default, file-first): per-scope cgroup v2 `memory.reclaim` with `swappiness=0`, only for applications included in the scope; no PAGEOUT, no privileged helper.
- Manual M0 whole-machine page-cache clean (`drop_caches=1`) through the fixed root helper and Polkit action, with confirmation dialog and honest result reporting.
- System tray: StatusNotifierItem icon with a 60-sample history sparkline and DBusMenu (status line, Show window, Clean now, Quit).
- Live memory diagnostics: physical memory, swap and ZRAM; read-only memory composition page with PSI and refault pressure.
- Automatic cleaning rules (threshold, hysteresis, cooldown, interval, PSI guard, mechanism mask) in Settings → Advanced; off by default, file-first only when enabled.
- Settings schema 2 with atomic writes, 0600 permissions, corrupt/future-schema backup and restore, English/Simplified Chinese, light/dark theme.
- Transactional install, rollback and uninstall; release bundle and reproducible tarball via `scripts/package-release.sh`; release PKGBUILD in `packaging/PKGBUILD.release`.
- Known limitations: no fixed freed amount promised; `Cached`/`MemFree` changes are not net physical memory freed; PAGEOUT (M1) and scope-slab disabled (measured net benefit failed); global slab not enabled; real application cooperative reclaim unsupported; not feature-equivalent to Windows Mem Reduct 3.5.2 (full-page pixel identity NOT PASS).

## Unreleased — governance baseline (2026-10-25)
- Adopt `AGENTS.md`, structured long/mid/short memory, ADRs, PRD, security, architecture, test matrix, roadmap, Codex handoff prompts, PR and Issue templates.
- Keep v0.2.0 prototype source unchanged in function; no claim of executable GUI validation.
- Harden GitHub bootstrap script and GitHub Actions validation workflow.

## v0.2.0 — initial Zamak prototype (local only)
- Zamak native UI code, read-only RAM sampling, cache drop helper, async privilege request; tested C helpers only.
