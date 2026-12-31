/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: experimental layered reclaim planner.
 *
 * Layer 1: the existing file-first engine (unchanged default).
 * Layer 2: an anonymous candidate only when cold-page evidence is sufficient
 *          AND the swap backend risk is acceptable (never on UNKNOWN/HIGH).
 * Layer 3: stop when yield is low or risk rises.
 *
 * The planner is pure/deterministic: it takes a scope snapshot, cold evidence
 * and a swap-backend assessment, and returns a plan.  It never writes a
 * cgroup, never selects a real user application, and never claims ZRAM-only
 * unless the swap assessment actually observed ZRAM receiving the new swap.
 */
#ifndef MEMREDUCT_RECLAIM_PLANNER_H
#define MEMREDUCT_RECLAIM_PLANNER_H

#include <stdint.h>

#include "cold_anon.h"
#include "scheduler.h"
#include "swap_backend.h"

enum mr_plan_layer {
    MR_PLAN_LAYER_NONE = 0,
    MR_PLAN_LAYER_FILE_FIRST = 1,
    MR_PLAN_LAYER_ANON = 2,
    MR_PLAN_LAYER_STOP = 3
};

enum mr_plan_stop {
    MR_PLAN_STOP_NONE = 0,
    MR_PLAN_STOP_NO_CANDIDATE = 1,
    MR_PLAN_STOP_FILE_FIRST_PREFERRED = 2,
    MR_PLAN_STOP_ANON_DISABLED = 3,
    MR_PLAN_STOP_COLD_EVIDENCE_INSUFFICIENT = 4,
    MR_PLAN_STOP_SWAP_BACKEND_UNKNOWN = 5,
    MR_PLAN_STOP_DISK_SWAP_RISK_HIGH = 6,
    MR_PLAN_STOP_ZRAM_UNHEALTHY = 7,
    MR_PLAN_STOP_LOW_YIELD = 8,
    MR_PLAN_STOP_PSI_HIGH = 9,
    MR_PLAN_STOP_BUDGET_ZERO = 10
};

struct mr_plan_config {
    uint64_t max_request_bytes;          /* 256 MiB */
    uint64_t min_request_bytes;          /* 16 MiB */
    uint32_t medium_risk_budget_percent; /* 50 */
    uint32_t psi_stop_centi;             /* 1200 */
    uint32_t reaccess_mib_per_s;         /* 30 MiB/s conservative */
    uint32_t zram_compression_ratio_centi; /* 120 */
};

struct mr_plan_candidate {
    enum mr_plan_layer layer;
    int64_t reclaimable_bytes;
    int confidence;          /* enum mr_cold_confidence; file-first = SUFFICIENT */
    int64_t compression_cost_bytes;
    int disk_swap_risk;      /* enum mr_swap_risk */
    int64_t reaccess_cost_ms;
    uint64_t request_budget_bytes;
    enum mr_plan_stop stop;
    int zram_only_observed;
    char reason[160];
};

struct mr_plan {
    enum mr_plan_layer selected_layer;
    struct mr_plan_candidate file_first;
    struct mr_plan_candidate anon;
    enum mr_plan_stop stop;
    int zram_only_observed;
    char reason[160];
};

void mr_plan_config_default(struct mr_plan_config *cfg);

int mr_reclaim_plan(const struct mr_sched_scope *scope,
                    const struct mr_sched_config *sched_cfg,
                    const struct mr_cold_anon_evidence *cold,
                    const struct mr_swap_backend_assessment *swap,
                    const struct mr_plan_config *cfg,
                    struct mr_plan *out);

const char *mr_plan_layer_name(enum mr_plan_layer layer);
const char *mr_plan_stop_name(enum mr_plan_stop stop);

#endif
