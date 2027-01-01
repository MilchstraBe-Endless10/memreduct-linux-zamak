# Changelog

## Unreleased
- UI parity (Issue #3): real X11 Shift+Tab reverse navigation. The native GTK key bridge now records whether a delivered Tab event came from `ISO_Left_Tab` or Shift+Tab and exposes it synchronously via `mr_gui_take_shift_tab()`; main-window focus cycles backwards, cross-process picker/confirmation focus and clean confirmation accept reverse Tab, and settings focus accepts both `Shift+Tab` and `ISO_Left_Tab`. The P2E Xvfb lane injects real `ISO_Left_Tab` and `shift+Tab` on the main and settings windows with no clean-activation path; `tests/test_ui_parity.py` and Zamak unit tests guard the contract. Remaining UI parity items (global hotkey, autostart/start-minimized, minimize-to-tray, real tray-host/sparkline verification, update check, full-page pixel parity) are still open; see `docs/UI-PARITY-STATUS.md`. No release artifact was rebuilt; v0.4.0-beta.2 remains unchanged.
- R19-C analysis adds a separate scope-local mechanism endpoint (`mechanism_verdict`, `mechanism_supported`, `claims.scope_file_reduction_claimed`) for control-adjusted T1 scope file reduction; host MemAvailable verdict and safety gates are unchanged.
- Re-analysis of the 10-block mlock run (`~/.capy/work/r19c-mlock-full-out/records.json`, original manifest verified) keeps host verdict `INCONCLUSIVE` and `net_benefit_claimed=false`, while mechanism endpoint is `PASS`: Quick T1 adjusted scope file `-113.64 MiB` (95% CI -145.91 to -81.37 MiB), Smart `-120.16 MiB` (95% CI -161.28 to -79.04 MiB). 30/60/300 s host-window exploration is noisy (control drift -421.96/-434.35/-411.11 MiB; only Smart 60 s CI > 0); no sustained or net-benefit claim.
- R19-D product-side hot-page protection: recent-refault scoring and post-batch feedback now share `mr_rs_recent_refault_high()` with the existing 10%/s ratio plus an absolute floor (`max_refault_pages_per_s=64`, strictly above 64 pages/s); each successful file batch observes scope stats for at least 250ms from action start and stops with `refault_high` when recent refault is high. No mlock or safety-gate relaxation.
- Added `scripts/r19d_hot_page_product.py` real-host probe and tests; real probe (cold 32 MiB / hot 32 MiB, 64 KiB/1ms, quick, no mlock) shows the updated CLI reports `stop=refault_high` and `scope_refault_file_pages=425` while the baseline CLI reports `stop=none` and `0` for the same action; both observe 1344 pages of delayed refault in the post window. Evidence under `~/.capy/work/r19d-hotprod-{after,before}/final-quick-cold32-hot32`. No net-benefit, sustained-benefit or latency-improvement claim; v0.4.0-beta.2 release artifacts are unchanged.

- Added `scripts/r20_anon_paired_experiment.py` and `tests/test_r20_anon_paired.py` (15 tests): randomized balanced Control/Anon paired real-host protocol with bounded self-owned scopes, 96 MiB anon fixture, reversible per-scope `memory.high=80 MiB→max` priming, T0/T1/+30/+60/+300 sampling, Control-adjusted MemAvailable analysis and a separate scope-local anon-reduction mechanism endpoint; pilot runs never claim host net benefit.
- R20 3-block paired pilot (script commit `ecdcd27`, ~1812 s) completed with 6/6 valid arms, no safety violations, Anon 3 batches `budget_spent` per block (`requested=accepted` 37,858,304 / 40,275,968 / 38,457,344 B; `scope_anon_delta_bytes` -37,691,392 / -40,046,592 / -37,998,592 B); Control-adjusted T1 scope anon delta mean -37.31 MiB (95% CI -40.37 to -34.26 MiB), mechanism `PASS`; host T1/30/60/300 adjusted MemAvailable means +49.72 / -58.80 / +180.42 / +271.38 MiB with all 95% CIs crossing zero; `verdict=INCONCLUSIVE`, `complete_blocks=3/10`, `net_benefit_claimed=false`. Evidence under `~/.capy/work/r20-anon-paired-3block-pilot`; no net-benefit, sustained-benefit, compression or latency claim; v0.4.0-beta.2 release artifacts unchanged.

## v0.4.0-beta.2 — public beta (2027-01-01)
- R19-C experiment harness: `--mlock-hot` locks the synthetic 16 MiB hot fixture and `--age 0` keeps the freshly written cold fixture resident at T0; scope-local refault, 512 MiB hard floor and workload latency/error gates are unchanged.
- R19-C full 10-block real-host run (commit `fce76e59`, merged by PR #87; 9064 s) completed with verdict `INCONCLUSIVE`, `complete_blocks=10/10`, `safety_fail=false`, `net_benefit_claimed=false`, no invalid blocks and no safety stops. Quick 10/10 valid (T1 adjusted mean +40,939,929.6 B, 95% CI -34,069,196.56 to +115,949,055.76 B); Smart 10/10 valid (T1 adjusted mean +62,330,470.4 B, 95% CI -66,722,812.11 to +191,383,752.91 B); both CIs cross zero. No net-benefit claim.
- Production-release binary artifacts are byte-identical to v0.4.0-beta.1 (GUI `1edea555…`, helper `00d0debcd…`, policy `1f4eced3…`); release packaging and bilingual notes updated.

## v0.4.0-beta.1 — public beta (2026-12-31)
- First published public beta; includes the paused v0.3.0-beta.1 (R11 production-release) baseline and the R12–R22 product stack.
- Balanced clean (default, file-first): per-scope cgroup v2 `memory.reclaim` with `swappiness=0` for user-delegated application scopes; no PAGEOUT, no privileged helper, no system Swap/ZRAM changes.
- Explicit opt-in anonymous/ZRAM reclaim: `--allow-anon` in the CLI; GUI Smart/Deep confirmation; file-only Quick and automatic cleaning; anon engine default off.
- Unified multi-ZRAM accounting, explicit target semantics (`--target-used` / `--target-available`), dynamic budgets, candidate protection, SwapCached measurement, and clearer CLI/JSON audit fields and stop reasons.
- Automatic cleaning rules with used-percent threshold, hysteresis, cooldown, interval, PSI guard and mechanism mask; off by default, file-first only when enabled.
- Bilingual result card (default zh-CN), tray sparkline and DBusMenu, read-only memory composition page with PSI/refault pressure, settings schema 2 with atomic writes and recovery, transactional install/rollback/uninstall.
- Read-only anon/ZRAM preflight (`scripts/check-anon-preflight.sh`); missing or unreadable telemetry fails closed.
- R19-C real-host controlled rerun and R20 opt-in anon multi-batch validation recorded with raw data: R19-C rerun verdict FAIL with complete_blocks=5/10 (Quick 7/10 valid, Smart 6/10 valid, five real-host safety stops: one 512 MiB hard-floor host MemAvailable stop and four scope-local file refault stops; PR #85 target_met retry succeeded in Smart block 0); R20 opt-in anon 3-batch run accepted 33,718,784 B with scope_refault_anon_pages=0. Neither is a net-benefit claim.
- `zam.toml` manifest version aligned to `0.4.0` (release `v0.4.0-beta.1`); production-release artifacts rebuilt on the final main commit and bound by `production-release-sha256.txt`.

## v0.3.0-beta.1 — paused first public beta candidate (2026-12-27)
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
