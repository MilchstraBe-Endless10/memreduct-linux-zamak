/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Production-build gate: the workingset helper path IS compiled in.
 *
 * Linked only by scripts/ci/build-production-crossproc-gui.sh, which swaps
 * this translation unit in place of production_workingset_gate_default.c.
 * Enabling the capability is an owner-approved build choice; it does not by
 * itself authorize any reclaim — the helper still demands pkexec
 * authorization per run, re-derives every identity field from /proc, and
 * refuses on any pressure gate.
 */
#include <stdint.h>

int64_t mr_workingset_gui_enabled(void) {
    return 1;
}
