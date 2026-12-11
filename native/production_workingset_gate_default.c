/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Default-build gate: the workingset helper path is NOT compiled in.
 *
 * workingset_bridge.c consults the capability only through
 * mr_workingset_gui_enabled(), so linking this translation unit means the
 * GUI can never arm or run the privileged workingset helper: no environment
 * variable, config file, or runtime call can flip it, because the enabling
 * definition simply does not exist in this binary.
 *
 * The production build script swaps in production_workingset_gate_enabled.c
 * instead of this file — the deliberate, auditable TU-choice pattern the
 * page-cache, crossproc and advise gates already use (zam's [native] table
 * has no defines field). Installation of the helper itself remains a separate
 * owner decision recorded in docs/Q18-C-WORKINGSET-HELPER-DESIGN.md §9.
 */
#include <stdint.h>

int64_t mr_workingset_gui_enabled(void) {
    return 0;
}
