/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: experimental layered reclaim planner.  See native/reclaim_planner.h.
 */
#include <stdio.h>
#include <string.h>

#include "reclaim_planner.h"

#define MIB (1024ull * 1024ull)

void mr_plan_config_default(struct mr_plan_config *cfg)
{
    if (!cfg) return;
    memset(cfg, 0, sizeof *cfg);
    cfg->max_request_bytes = 256ull * MIB;
    cfg->min_request_bytes = 16ull * MIB;
    cfg->medium_risk_budget_percent = 50;
    cfg->psi_stop_centi = 1200;
    cfg->reaccess_mib_per_s = 30;
    cfg->zram_compression_ratio_centi = 120;
}

static uint64_t min_u64(uint64_t a, uint64_t b) { return a < b ? a : b; }

int mr_reclaim_plan(const struct mr_sched_scope *scope,
                    const struct mr_sched_config *sched_cfg,
                    const struct mr_cold_anon_evidence *cold,
                    const struct mr_swap_backend_assessment *swap,
                    const struct mr_plan_config *cfg,
                    struct mr_plan *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->selected_layer = MR_PLAN_LAYER_NONE;
    out->stop = MR_PLAN_STOP_NONE;
    out->zram_only_observed = 0;
    struct mr_plan_config local;
    if (!cfg) {
        mr_plan_config_default(&local);
        cfg = &local;
    }

    /* Layer 1: existing file-first engine. */
    out->file_first.layer = MR_PLAN_LAYER_FILE_FIRST;
    out->file_first.confidence = MR_COLD_SUFFICIENT;
    out->file_first.disk_swap_risk = MR_SWAP_RISK_LOW;
    int64_t file_bytes = (scope && sched_cfg)
                             ? mr_sched_estimate_scope_file_first(scope,
                                                                  sched_cfg)
                             : 0;
    if (file_bytes < 0) file_bytes = 0;
    out->file_first.reclaimable_bytes = file_bytes;
    uint64_t file_budget = min_u64((uint64_t)file_bytes,
                                   cfg->max_request_bytes);
    if (file_bytes > 0 && file_budget >= cfg->min_request_bytes) {
        out->file_first.request_budget_bytes = file_budget;
        out->file_first.stop = MR_PLAN_STOP_NONE;
        snprintf(out->file_first.reason, sizeof out->file_first.reason,
                 "file_first_estimate");
    } else {
        out->file_first.request_budget_bytes = 0;
        out->file_first.stop = MR_PLAN_STOP_LOW_YIELD;
        snprintf(out->file_first.reason, sizeof out->file_first.reason,
                 "file_first_below_min");
    }

    /* Layer 2: anonymous candidate, only with sufficient cold evidence and
     * acceptable swap backend risk. */
    out->anon.layer = MR_PLAN_LAYER_ANON;
    out->anon.confidence = cold ? cold->confidence : MR_COLD_UNKNOWN;
    out->anon.disk_swap_risk = swap ? swap->risk : MR_SWAP_RISK_UNKNOWN;
    out->anon.reclaimable_bytes =
        cold ? cold->observed_inactive_anon_bytes : 0;
    out->anon.stop = MR_PLAN_STOP_NONE;
    if (!sched_cfg || !sched_cfg->anon_enabled) {
        out->anon.stop = MR_PLAN_STOP_ANON_DISABLED;
        snprintf(out->anon.reason, sizeof out->anon.reason, "anon_disabled");
    } else if (!cold || !cold->valid ||
               cold->confidence != MR_COLD_SUFFICIENT ||
               !cold->candidate_allowed) {
        out->anon.stop = MR_PLAN_STOP_COLD_EVIDENCE_INSUFFICIENT;
        snprintf(out->anon.reason, sizeof out->anon.reason, "%s",
                 cold ? mr_cold_reason_name(cold->reason) : "no_cold_evidence");
    } else if (!swap || !swap->valid || swap->fail_closed ||
               swap->risk == MR_SWAP_RISK_UNKNOWN) {
        out->anon.stop = MR_PLAN_STOP_SWAP_BACKEND_UNKNOWN;
        snprintf(out->anon.reason, sizeof out->anon.reason, "%s",
                 swap ? swap->reason : "no_swap_assessment");
    } else if (swap->risk == MR_SWAP_RISK_HIGH) {
        if (strstr(swap->reason, "zram_unhealthy")) {
            out->anon.stop = MR_PLAN_STOP_ZRAM_UNHEALTHY;
        } else {
            out->anon.stop = MR_PLAN_STOP_DISK_SWAP_RISK_HIGH;
        }
        snprintf(out->anon.reason, sizeof out->anon.reason, "%s",
                 swap->reason);
    } else if (swap->psi_some_avg10_centi >= (int64_t)cfg->psi_stop_centi) {
        out->anon.stop = MR_PLAN_STOP_PSI_HIGH;
        snprintf(out->anon.reason, sizeof out->anon.reason, "psi_high");
    } else {
        int64_t sched_cap = (scope && sched_cfg)
                                ? mr_sched_estimate_scope_anon(scope,
                                                               sched_cfg)
                                : 0;
        int64_t estimate = cold->estimated_cold_bytes;
        if (sched_cap > 0 && estimate > sched_cap) estimate = sched_cap;
        if (estimate < 0) estimate = 0;
        out->anon.reclaimable_bytes = estimate;
        int64_t ratio_centi =
            (int64_t)(swap->zram_ratio_orig_to_compr * 100.0);
        if ((swap->backend_observed == MR_SWAP_BACKEND_ZRAM ||
             swap->backend_observed == MR_SWAP_BACKEND_MIXED) &&
            ratio_centi > 0) {
            out->anon.compression_cost_bytes = estimate * 100 / ratio_centi;
        }
        if (cfg->reaccess_mib_per_s > 0) {
            out->anon.reaccess_cost_ms =
                estimate * 1000 /
                ((int64_t)cfg->reaccess_mib_per_s * (int64_t)MIB);
        }
        uint64_t budget = min_u64((uint64_t)estimate, cfg->max_request_bytes);
        if (swap->risk == MR_SWAP_RISK_MEDIUM) {
            budget = budget * cfg->medium_risk_budget_percent / 100;
        }
        if (budget < cfg->min_request_bytes) {
            out->anon.stop = MR_PLAN_STOP_LOW_YIELD;
            snprintf(out->anon.reason, sizeof out->anon.reason,
                     "below_min_request");
        } else {
            out->anon.request_budget_bytes = budget;
            out->anon.stop = MR_PLAN_STOP_NONE;
            snprintf(out->anon.reason, sizeof out->anon.reason,
                     "cold_evidence_and_backend_ok");
            out->anon.zram_only_observed =
                swap->zram_only_observed &&
                swap->backend_observed == MR_SWAP_BACKEND_ZRAM &&
                swap->risk == MR_SWAP_RISK_LOW;
        }
    }

    /* Layer 3: select or stop. */
    if (out->file_first.request_budget_bytes > 0) {
        out->selected_layer = MR_PLAN_LAYER_FILE_FIRST;
        out->stop = MR_PLAN_STOP_NONE;
        snprintf(out->reason, sizeof out->reason, "file_first_selected");
        out->anon.request_budget_bytes = 0;
        out->anon.stop = MR_PLAN_STOP_FILE_FIRST_PREFERRED;
        snprintf(out->anon.reason, sizeof out->anon.reason,
                 "file_first_preferred");
        out->anon.zram_only_observed = 0;
    } else if (out->anon.request_budget_bytes > 0) {
        out->selected_layer = MR_PLAN_LAYER_ANON;
        out->stop = MR_PLAN_STOP_NONE;
        snprintf(out->reason, sizeof out->reason, "anon_selected");
        out->zram_only_observed = out->anon.zram_only_observed;
    } else {
        out->selected_layer = MR_PLAN_LAYER_STOP;
        if (out->anon.stop != MR_PLAN_STOP_NONE) {
            out->stop = out->anon.stop;
            snprintf(out->reason, sizeof out->reason, "%s", out->anon.reason);
        } else if (out->file_first.stop != MR_PLAN_STOP_NONE) {
            out->stop = out->file_first.stop;
            snprintf(out->reason, sizeof out->reason, "%s",
                     out->file_first.reason);
        } else {
            out->stop = MR_PLAN_STOP_NO_CANDIDATE;
            snprintf(out->reason, sizeof out->reason, "no_candidate");
        }
    }
    return 0;
}

const char *mr_plan_layer_name(enum mr_plan_layer layer)
{
    switch (layer) {
    case MR_PLAN_LAYER_FILE_FIRST: return "file_first";
    case MR_PLAN_LAYER_ANON: return "anon";
    case MR_PLAN_LAYER_STOP: return "stop";
    default: return "none";
    }
}

const char *mr_plan_stop_name(enum mr_plan_stop stop)
{
    switch (stop) {
    case MR_PLAN_STOP_NO_CANDIDATE: return "no_candidate";
    case MR_PLAN_STOP_FILE_FIRST_PREFERRED: return "file_first_preferred";
    case MR_PLAN_STOP_ANON_DISABLED: return "anon_disabled";
    case MR_PLAN_STOP_COLD_EVIDENCE_INSUFFICIENT: return "cold_evidence_insufficient";
    case MR_PLAN_STOP_SWAP_BACKEND_UNKNOWN: return "swap_backend_unknown";
    case MR_PLAN_STOP_DISK_SWAP_RISK_HIGH: return "disk_swap_risk_high";
    case MR_PLAN_STOP_ZRAM_UNHEALTHY: return "zram_unhealthy";
    case MR_PLAN_STOP_LOW_YIELD: return "low_yield";
    case MR_PLAN_STOP_PSI_HIGH: return "psi_high";
    case MR_PLAN_STOP_BUDGET_ZERO: return "budget_zero";
    default: return "none";
    }
}
