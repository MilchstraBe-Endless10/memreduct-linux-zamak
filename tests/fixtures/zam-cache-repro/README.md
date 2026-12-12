# zam 0.2.0 native object-cache defect — minimal reproduction fixture

This directory is a self-contained zam project that reproduces, in isolation,
the native object-cache defect recorded on PR #24 by Agent A's real build:

> zam 0.2.0's C object cache does not track transitive `#include` changes.
> Editing `native/gui_window.c` while `native/gui_window_ci.c` (the 3-line
> wrapper that `#include "gui_window.c"`) is untouched yields `OBJECT HIT`,
> stale objects, and — in the worst case — an `undefined reference` link
> failure. The output binary name hash (`build/memreduct_zamak-<hash>`) is
> likewise insensitive to native content.

## Layout

- `zam.toml` — lists `native/a.c` and `native/c.c` only; `b.c` reaches the
  compiler exclusively through `a.c`'s `#include "b.c"`, exactly mirroring the
  `gui_window_ci.c → gui_window.c` relationship in the main project.
- `native/b.c` — included file whose edits zam's cache does not see.
- `native/c.c` — second translation unit used by the link-failure stage.
- `run_repro.sh` — copies this fixture to a temp dir and demonstrates both
  failure modes; exits 0 when both stages reproduced, 1 when zam behaved
  correctly.
- `evidence-zam-0.2.0.log` — captured output of a real run (zam 0.2.0,
  `zamak-linux-x64`).

## Failure modes reproduced

1. **Silent staleness (stage 1):** `b.c` is edited, `a.c` untouched →
   `OBJECT HIT ... native/a.c` reuses the object compiled from the old `b.c`;
   the linked binary keeps the old behaviour with no error at all.
2. **Undefined reference (stage 2):** `b.c` renames a function and `c.c` is
   updated to the new name. `c.c` recompiles (its own content changed), but
   `a.c`'s stale object still defines the old name → link fails:
   `undefined reference to 'h'`.

Both match the A-line observation that modifying `gui_window.c` alone broke
the link until the cache was bypassed with a fresh `ZAMAK_CACHE_DIR`.

## Relationship to the workaround

`scripts/zam-build.sh` (repo root) is the project-level workaround: it hashes
the full transitive include closure via `cc -MM` and forces a full rebuild
with a fresh `ZAMAK_CACHE_DIR` whenever that closure changes. It is a
**workaround, not a fix** — the cache key itself lives in the closed-source
npm binary `zamak-linux-x64/bin/zam` and cannot be patched here. See
`docs/UPSTREAM-ZAMAK-CACHE-ISSUE.md` for the upstream report.

This fixture is test-only: no production script builds it, it needs no GTK,
no network, no privileges, and never touches real memory.
