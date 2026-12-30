# Mem Reduct Zamak — unreleased productization draft

**Status: draft only — no version, tag, release, or package is created by this document.**

This draft describes the R21 productization and R22 readiness work after the v0.3.0-beta.1 release. The accepted production-release profile and its page-cache gate remain unchanged; the cross-process, advise, and workingset gates stay disabled by default.

## Highlights (draft)

- **Anonymous/ZRAM reclaim is explicit opt-in.** Quick and automatic cleaning remain file-only. The CLI requires `--allow-anon` for bounded anonymous-page reclaim; the GUI Smart/Deep confirmation page states that cold anonymous reclaim is opt-in and runs only after Execute. The engine default is off when no explicit choice is made.
- **Clearer audit and stop reporting.** CLI text/JSON reports expose `anon_policy`, `allow_anon`, readable stop reasons, and the existing candidate audit fields (phase, recent anonymous refault window/delta/rate/ratio, `no_anon` vs `telemetry_missing`). GUI result text keeps the R20 `refault_high` / `refault_unknown` bilingual explanations. Unknown telemetry remains unknown and is never zero-filled.
- **Read-only anon/ZRAM preflight.** `scripts/check-anon-preflight.sh` reports cgroup v2 capability, swap devices, ZRAM health/room, and `anon_runtime_ready` without writing the system; missing or unreadable fields fail closed. The production-release preflight summary reports `anon_policy=opt_in anon_default=off`.
- **R19 accounting and experiment-analysis closure.** A successful file reclaim write with zero measured scope reduction no longer reports `OK` (it stays `PARTIAL`, with execution acceptance separate from measured reduction); unreadable `memory.current` surfaces as `telemetry_missing`; `no_progress` is an early-stop status; R19-C `analyze` invalidates blocks whose Control arm exceeds its own host refault/swap limits (`control_host_io_violation`).
- **Real-host controlled validation.** R19-C now runs on the current real machine inside the user's delegated cgroup v2 `app.slice`; preflight and dry-run pass with no workload started and no Swap/ZRAM changes. R19-C/R20 controlled measurements are recorded as raw data before any benefit claim; no net memory gain, compression savings, or latency improvement is claimed by this draft.

## Not claimed / current limits

- R19-C and R20 real-host controlled measurements (Issue #69) are recorded with original data; until those measurements are complete, this draft does not claim net memory gain, compression savings, or latency improvements.
- No host Swap/ZRAM changes, PAGEOUT, global `drop_caches`, or system file installation were performed for this draft.
- This is not feature-equivalent to Windows Mem Reduct 3.5.2; PAGEOUT (M1) remains disabled, and full-page pixel identity remains NOT PASS.

Release version, packaging, checksums, and publication require a separate R22 decision and approval; the current PR stack audit and pre-release checklist are in `docs/R22-RELEASE-READINESS.md`. No release, tag, package, or checksum was created by this draft.
