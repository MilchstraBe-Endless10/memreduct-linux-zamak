/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Opt-in-build gate: cross-process workingset advisory IS compiled in.
 *
 * This translation unit exists only in builds produced by
 * scripts/ci/build-production-crossproc-gui.sh. It is never part of the
 * default build (zam.toml lists the default gate instead), so a normal zam
 * build can never link a binary where mr_crossproc_advise() is armed.
 *
 * Compile-time presence is still only the first gate. The second gate is run
 * time: mr_crossproc_arm_approval() must have armed the exact plan about to
 * run, and the arm is consumed by that single run. No application code arms
 * it; only tests do, against their own throwaway child. See ADR-0007. */
#include "crossproc_advise.h"

int64_t mr_crossproc_advise_enabled(void) {
    return 1;
}
