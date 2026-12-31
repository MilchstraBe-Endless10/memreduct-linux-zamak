# Mem Reduct Zamak — unreleased productization draft

**Status: draft only — no version, tag, release, or package is created by this document.**

This draft describes the R21 productization and R22 readiness work after the v0.3.0-beta.1 release. The accepted production-release profile and its page-cache gate remain unchanged; the cross-process, advise, and workingset gates stay disabled by default.

## Highlights (draft)

- **Anonymous/ZRAM reclaim is explicit opt-in.** Quick and automatic cleaning remain file-only. The CLI requires `--allow-anon` for bounded anonymous-page reclaim; the GUI Smart/Deep confirmation page states that cold anonymous reclaim is opt-in and runs only after Execute. The engine default is off when no explicit choice is made.
- **Clearer audit and stop reporting.** CLI text/JSON reports expose `anon_policy`, `allow_anon`, readable stop reasons, and the existing candidate audit fields (phase, recent anonymous refault window/delta/rate/ratio, `no_anon` vs `telemetry_missing`). GUI result text keeps the R20 `refault_high` / `refault_unknown` bilingual explanations. Unknown telemetry remains unknown and is never zero-filled.
- **Read-only anon/ZRAM preflight.** `scripts/check-anon-preflight.sh` reports cgroup v2 capability, swap devices, ZRAM health/room, and `anon_runtime_ready` without writing the system; missing or unreadable fields fail closed. The production-release preflight summary reports `anon_policy=opt_in anon_default=off`.
- **R19 accounting and experiment-analysis closure.** A successful file reclaim write with zero measured scope reduction no longer reports `OK` (it stays `PARTIAL`, with execution acceptance separate from measured reduction); unreadable `memory.current` surfaces as `telemetry_missing`; `no_progress` is an early-stop status; R19-C real-host analysis records host-wide PSI/refault/swap as control-adjusted descriptive outcomes instead of aborting on background host pressure, while keeping scope-local refault, workload latency/error, and host MemAvailable floor gates.
- **Real-host controlled validation.** R19-C runs on the current real machine inside the user's delegated cgroup v2 `app.slice`; preflight blocks only on missing capability/capacity/tools or the 512 MiB hard floor / fixture headroom, and host MemAvailable/PSI pressure above that floor is recorded as warnings instead of blocking runs. R19-C/R20 controlled measurements are recorded as raw data before any benefit claim; no net memory gain, compression savings, or latency improvement is claimed by this draft.

## Not claimed / current limits

- R19-C and R20 real-host controlled measurements (Issue #69) are recorded with original data: the full R19-C 10-block run (8918s) completed with verdict `FAIL` and `complete_blocks=8/10` (Smart 10/10 valid but T1 CI low < 0; Quick block 9 scope-local refault 284.31>64, block 6 CLI `target_met` zero-action from a +559 MB host MemAvailable jump); the R20 opt-in anon path executed a 3-batch 33,718,784 B run on a bounded scope with `scope_refault_anon_pages=0` (raw JSON in `~/.capy/work/r20-real-multi-1/cli.json`); neither is a net-benefit claim; this draft does not claim net memory gain, compression savings, or latency improvements.
- No host Swap/ZRAM changes, PAGEOUT, global `drop_caches`, or system file installation were performed for this draft.
- This is not feature-equivalent to Windows Mem Reduct 3.5.2; PAGEOUT (M1) remains disabled, and full-page pixel identity remains NOT PASS.

Release version, packaging, checksums, and publication require a separate R22 decision and approval; the current PR stack audit and pre-release checklist are in `docs/R22-RELEASE-READINESS.md`. No release, tag, package, or checksum was created by this draft.
