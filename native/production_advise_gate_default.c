/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Default-build gate: cross-process workingset advisory is NOT compiled in.
 *
 * crossproc_advise.c consults the capability only through
 * mr_crossproc_advise_enabled(), so linking this translation unit means the
 * process_madvise() path can never be armed or run: no environment variable,
 * config file, or runtime call can flip it, because the enabling definition
 * simply does not exist in this binary. The crossproc production build script
 * compiles production_advise_gate_enabled.c instead of this file, which is the
 * deliberate, auditable decision recorded in ADR-0007 territory and reviewed
 * per release. Owner approval for the swap-in: 2026-11-27 (Q18 close-out,
 * Q18-C-GATE-FORENSICS.md §8.1).
 *
 * This file replaces the former MEMREDUCT_ENABLE_PRODUCTION_ADVISE ifdef:
 * zam's [native] table has no defines field, so the capability switch is a
 * translation-unit choice, the same pattern the page-cache and crossproc
 * capability gates already use. */
#include "crossproc_advise.h"

int64_t mr_crossproc_advise_enabled(void) {
    return 0;
}
