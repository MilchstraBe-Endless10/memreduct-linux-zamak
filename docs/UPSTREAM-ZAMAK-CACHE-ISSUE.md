# Upstream bug report: zam 0.2.0 native object cache ignores transitive `#include` changes

> **Status: prepared for manual submission, not sent.** The issue tracker
> exists at <https://github.com/VeyraLux/Zamak/issues>. Posting is a public
> action on the user's GitHub identity and therefore needs the user's explicit
> approval. The text below is ready to paste; the reproduction fixture lives in
> `tests/fixtures/zam-cache-repro/` and was verified against the released
> `zamak-linux-x64` 0.2.0 npm binary.

**Affected version:** `@veyralux/zamak` 0.2.0 (`zamak-linux-x64` binary;
`zam --version` → `0.2.0`)

## Summary

zam 0.2.0's native (C) object cache keys each translation unit by the content
of the `.c` file listed in `zam.toml [native] sources`. It does **not** track
transitive `#include` changes. When a header, or another `.c` file that only
reaches the compiler through a `#include "x.c"` directive, is modified, the
next `zam build` reports `OBJECT HIT` for the unchanged top-level file and
reuses the stale object. Consequences observed in one real project:

1. **Silent staleness** — the linked binary keeps the old behaviour with no
   error or warning.
2. **Hard link failure** — when the included file renames/removes a symbol
   that another (freshly recompiled) unit references, the build dies with
   `undefined reference`.
3. **Output name is not content-addressed for native changes** — the linked
   binary name hash is identical before and after the stale/fresh rebuild, so
   `build/<project>-<hash>` cannot be used to tell the two apart.

The separate `corrupt cache entry` error seen in the same project appears when
`build/` retains a same-named output from an earlier build; `rm -rf build`
removes it. We did not fully characterise that second bug, but it compounds
the first (a stale HIT can collide with the old output file name).

## Minimal reproduction

Project layout (`zam.toml` lists `sources = ["native/a.c", "native/c.c"]`;
`b.c` is **not** listed and reaches the compiler only via `a.c`):

```c
/* native/a.c — listed in sources; includes b.c like a "wrapper" TU would */
#include <stdint.h>
#include "b.c"
int64_t mr_repro_f(void) { return f(); }
```

```c
/* native/b.c — initial content */
#include <stdint.h>
int64_t f(void) { return 1; }
int64_t g(void) { return 2; }
```

```c
/* native/c.c — listed in sources */
#include <stdint.h>
int64_t g(void);
int64_t mr_repro_c(void) { return g(); }
```

Baseline: `ZAMAK_CACHE_DIR=/tmp/c1 zam build .` →
`OBJECT MISS … native/a.c`, link OK.

**Stage 1 — silent staleness.** Change `b.c` to `int64_t f(void) { return 2; }`
and touch nothing else. Then:

```
$ ZAMAK_CACHE_DIR=/tmp/c1 zam build .
CACHE HIT …  main
OBJECT HIT f51948485684 native/a.c
LINK HIT 78cd909d23ad
```

The rebuilt binary still returns `1`. A build with a fresh
`ZAMAK_CACHE_DIR=/tmp/c2` returns `2`, confirming the object cache served a
stale unit compiled from the old `b.c`.

**Stage 2 — undefined reference.** Rename `g` → `h` in `b.c` and update `c.c`
to call `h` (c.c's own content changes, so it recompiles; `a.c` is untouched):

```
$ ZAMAK_CACHE_DIR=/tmp/c1 zam build .
CACHE HIT …  main
OBJECT HIT f51948485684 native/a.c
OBJECT MISS a05aee552d0b native/c.c
zam: native linking failed:
/usr/bin/ld: module2.o: in function `mr_repro_c':
program.c:(.text+0x1): undefined reference to `h'
```

The stale `a.c` object still defines `g`, so the fresh `c.c` object's
reference to `h` cannot be resolved.

A complete runnable fixture (with a script that runs both stages and asserts
the outcomes) is available at
`tests/fixtures/zam-cache-repro/` in
<https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak> (branch
`dev/c-zam-cache`); captured log: `evidence-zam-0.2.0.log`.

## Cache-key observations

From `strings` on the released binary plus black-box probing:

- Per-file object keys look like `OBJECT HIT <16 hex> native/a.c`; the key
  changes when the listed file's own content changes and does **not** change
  when any transitively included file changes.
- Cache artifacts are stored under `ZAMAK_CACHE_DIR` (default `~/.zam/cache`)
  as `<sha256>.obj` / `.zmo` / `.exe` with `.sha256` sidecars; the binary
  advertises a "path-independent content-addressed cache".
- The link key (and thus the output file name) does not incorporate the
  transitive include contents either: the same output hash is produced for
  builds that differ only inside an included file.

## Expected behaviour

The native object key (or at minimum the link key) should incorporate the
content of the full transitive `#include` closure of each listed source —
equivalently, whatever `cc -M`/`cc -MM` would report as dependencies — so that
editing a header or an included `.c` file invalidates the affected objects.

## Workaround used meanwhile (project level)

Hashing the include closure ourselves (`cc -MM` per listed source), and on any
change rebuilding with a fresh `ZAMAK_CACHE_DIR`. Implemented in
`scripts/zam-build.sh` in the repository above. It restores correctness but
loses incremental compilation for every deep-include edit, so it is a
workaround, not a substitute for the fix.

## Impact

Any project that uses the common wrapper-translation-unit pattern
(`gui_ci.c` including `gui.c`) or edits headers during development gets stale
binaries or broken builds on zam 0.2.0. The failure is silent in the common
case, which makes it dangerous: the binary looks up to date.
