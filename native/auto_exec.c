/* SPDX-License-Identifier: GPL-3.0-or-later */
/* R10-D: whitelist -> scheduler mechanism bridge. See auto_rules.h.
 *
 * This file is the ONLY place the editor's mechanism whitelist bits meet
 * the scheduler's mechanism enum. It deliberately contains no logic of its
 * own beyond the table lookup and the gate intersection:
 * - mr_auto_mech_to_sched: static table, mirrors the candidate list inside
 *   mr_sched_round (native/scheduler.c). Global drop_caches paths are NOT
 *   registered scheduler candidates, so they map to -1 no matter what the
 *   whitelist says — an automatic round can never reach them through this
 *   bridge, which is the enforcement of the "file-first verified paths
 *   only" product constraint.
 * - mr_auto_sched_gate_default: delegates to the scheduler's real gate
 *   mirrors (scope mechanisms always on for the user's own cgroups,
 *   cooperative trim only with a verified opted-in endpoint). Unknown ids
 *   gate to 0.
 * - mr_auto_executable_mechanisms: pure intersection. No I/O, no clocks,
 *   no environment reads.
 */
#include "auto_rules.h"
#include "scheduler.h"

#include <stddef.h>

int mr_auto_mech_to_sched(uint32_t mechanism_bit) {
    switch (mechanism_bit) {
    case MR_AUTO_MECH_SCOPE_FILE:
        return MR_SCHED_SCOPE_FILE_FIRST;
    case MR_AUTO_MECH_COOP_APP:
        return MR_SCHED_APP_COOP;
    case MR_AUTO_MECH_GLOBAL_PAGECACHE:
    case MR_AUTO_MECH_GLOBAL_SLAB:
    default:
        return -1;
    }
}

int mr_auto_sched_gate_default(int sched_mech_id) {
    switch (sched_mech_id) {
    case MR_SCHED_SCOPE_FILE_FIRST:
    case MR_SCHED_SCOPE_SLAB:
        return mr_sched_gate_scope_mechanisms();
    case MR_SCHED_APP_COOP:
        return mr_sched_gate_app_coop();
    case MR_SCHED_GLOBAL_PAGECACHE:
    case MR_SCHED_GLOBAL_SLAB:
    default:
        return 0;
    }
}

uint32_t mr_auto_executable_mechanisms(const struct mr_auto_rules *rules,
                                       int (*gate_fn)(int sched_mech_id)) {
    if (rules == NULL) return 0;
    uint32_t whitelist = rules->mechanism_mask;
    uint32_t out = 0;
    uint32_t bit = 1u;
    /* iterate the known editor bits only; KNOWN_MECH_MASK lives in
     * auto_rules.c, so spell the loop bound explicitly to stay decoupled */
    for (int i = 0; i < 4; i++, bit <<= 1) {
        if ((whitelist & bit) == 0) continue;
        int sched = mr_auto_mech_to_sched(bit);
        if (sched < 0) continue;           /* no registered execution path */
        if (gate_fn != NULL && !gate_fn(sched)) continue;
        out |= (1u << (uint32_t)sched);
    }
    return out;
}
