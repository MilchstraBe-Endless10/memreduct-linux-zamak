/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Conditional default balanced policy (Issue #12, Q14 line B).
 *
 * Pure decision logic. No open(), no write(), no sysfs, no clock. Every value
 * this file reasons about was measured by the caller and handed in, which is
 * what makes the whole branch surface reachable from a test without a cgroup.
 */
#include <stdint.h>
#include <string.h>

#include "balance_policy.h"

#define MIB (1024ull * 1024ull)

void mr_pol_config_default(struct mr_pol_config *out)
{
    if (out == NULL) return;
    memset(out, 0, sizeof(*out));
    /* Empire of cautious defaults. These are chosen so that a healthy machine
     * is left completely alone; they are NOT measured optima. Line A's replay
     * data is expected to move them, and this struct is the interface for
     * that calibration. */
    out->low_water_centi = 5000;       /* available under 50% of total */
    out->high_water_centi = 6500;      /* run ends at 65% */
    out->psi_trigger_centi = 500;      /* 5.00% some-stall to start */
    out->psi_worse_centi = 2000;       /* 20.00% = stop, we are the problem */
    out->pressure_dwell_ms = 2000;     /* stall must persist 2 s, not spike */
    out->cooldown_ms = 60000;          /* a refaulted scope rests 60 s */
    out->batch_bytes = 32ull * MIB;    /* one write, then decide again */
    out->max_batches = 8;              /* per-round ceiling */
    out->max_request_bytes = 256ull * MIB;
    out->cold_fraction_centi = 2500;   /* ask about at most 25% of inactive */
    out->refault_budget_centi = 1000;  /* >10% refaulted/file = hot scope */
    /* Q18-B. The baseline stop is the live lesson from t6: a run started at
     * PSI 7.32 and its own writes carried the peak to 12.89 - on an already
     * busy machine that is degradation, not "zero harm", so the honest
     * baseline answer is not to start. The peak band keeps that measured
     * excursion (+5.6pp) inside the tolerable range while stopping the
     * pattern that would repeat it worse. */
    out->psi_baseline_centi = 1500;    /* 15.00% some-stall: do not start here */
    out->psi_peak_rise_centi = 800;    /* peak over round start >= +8pp: stop */
    out->refault_penalty_centi = 5000; /* full 50% discount at 100% refault ratio */
}

void mr_pol_state_init(struct mr_pol_state *state)
{
    if (state == NULL) return;
    memset(state, 0, sizeof(*state));
    state->running = 0;
}

static uint64_t percent_of(uint64_t total, uint32_t centi)
{
    if (total == 0 || centi == 0) return 0;
    uint64_t whole = total / 10000ull;
    uint64_t rem = total % 10000ull;
    if (whole > UINT64_MAX / centi) return UINT64_MAX;
    uint64_t value = whole * centi;
    uint64_t tail = (rem * centi) / 10000ull;
    if (value > UINT64_MAX - tail) return UINT64_MAX;
    return value + tail;
}

/* A scope is a candidate only when its INACTIVE file pages are worth asking
 * for. Billing size alone is not evidence: a scope whose file charge is mostly
 * active_file is in use, and taking those pages back is how a refault storm
 * starts. */
static int scope_is_candidate(const struct mr_pol_config *config,
                              const struct mr_pol_scope *scope,
                              const struct mr_pol_evidence *evidence,
                              uint64_t *cold_out)
{
    *cold_out = 0;
    if (scope == NULL) return 0;
    if (scope->enrolled == 0) return 0;
    /* Unreadable telemetry is not "probably fine": it is a reason to skip. */
    if (scope->readable == 0) return 0;
    if (scope->inactive_file == 0) return 0;

    /* A scope that just gave pages back and got them straight back is cooling
     * down. Clearing it again would clear a healthy cache. */
    if (scope->cooldown_until_ms != 0 &&
        evidence != NULL && evidence->now_ms < scope->cooldown_until_ms)
        return 0;

    /* Refault history marks a scope whose "cold" pages are actually wanted.
     * Compare against the file charge, not against an absolute number: a big
     * scope can legitimately refault more pages than a small one. */
    if (scope->file_bytes > 0 && config->refault_budget_centi > 0) {
        uint64_t allowed = percent_of(scope->file_bytes,
                                      config->refault_budget_centi);
        if (scope->refault_file > allowed) return 0;
    }

    /* The cold source must dominate the active side, otherwise this is a scope
     * in active use and we leave it alone. Inactive only has to be non-trivial
     * relative to active, not larger — active_file legitimately outnumbers
     * inactive_file on a busy-but-healthy app. */
    uint64_t cold = scope->inactive_file;
    if (scope->active_file > 0 && cold < scope->active_file / 8ull) return 0;

    *cold_out = cold;
    return 1;
}

/* Pick the enrolled scope with the best cold score. The score is the scope's
 * cold estimate (inactive file) discounted by its own refault history: a scope
 * whose workingset_refault_file is large relative to its file charge has
 * already shown that what looks cold on its inactive list comes straight back,
 * so its "cold" pages are worth less - down to half credit at the penalty
 * cap. Choosing by raw inactive_file alone was the Q14 shape and it ranked a
 * refaulting 70 MiB scope above a quiet 60 MiB one; the discount is what makes
 * "cold" mean measured-cold instead of list-labeled-cold. Ties and
 * refault-free scopes keep the old largest-first order, so the Q14 pin
 * (largest cold source wins, all else equal) still holds. */
static int64_t pick_scope(const struct mr_pol_config *config,
                          const struct mr_pol_scope *scopes, uint32_t count,
                          const struct mr_pol_evidence *evidence,
                          uint64_t *cold_out)
{
    int64_t best = -1;
    uint64_t best_score = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint64_t cold = 0;
        if (!scope_is_candidate(config, &scopes[i], evidence, &cold)) continue;
        uint64_t score = cold;
        if (config->refault_penalty_centi > 0 && scopes[i].file_bytes > 0) {
            uint64_t ratio_num = scopes[i].refault_file;
            uint64_t ratio_den = scopes[i].file_bytes;
            if (ratio_num > ratio_den) ratio_num = ratio_den; /* cap at 1.0 */
            uint64_t discount = percent_of(ratio_num,
                                           config->refault_penalty_centi);
            uint64_t penalty = percent_of(cold, 10000u);
            if (discount < penalty) penalty = discount;
            if (penalty > score) penalty = score;
            score = cold - penalty;
        }
        if (best < 0 || score > best_score) {
            best = (int64_t)i;
            best_score = score;
        }
    }
    if (best >= 0 && cold_out != NULL) *cold_out = scopes[best].inactive_file;
    return best;
}

/* How much of one scope's cold pages this round may ask about. Bounded three
 * ways: the share of that scope's inactive list, the per-round request ceiling,
 * and what is left of the round budget. */
static uint64_t request_for(const struct mr_pol_config *config,
                            const struct mr_pol_state *state,
                            uint64_t cold)
{
    uint64_t share = percent_of(cold, config->cold_fraction_centi);
    if (share == 0) share = cold; /* a tiny scope still gets one honest ask */
    uint64_t budget = config->max_request_bytes;
    if (state->requested_this_round >= budget) return 0;
    uint64_t remaining = budget - state->requested_this_round;
    if (share > remaining) share = remaining;
    if (share > cold) share = cold;
    if (share > config->batch_bytes) share = config->batch_bytes;
    return share;
}

/* The three preconditions, together. Any one alone is not enough:
 *   - pressure without scarcity means someone else is busy, not us;
 *   - scarcity without pressure means a big cache is doing its job;
 *   - both without a suitable cold scope means there is nothing safe to take. */
static int preconditions_met(const struct mr_pol_config *config,
                             const struct mr_pol_evidence *evidence,
                             struct mr_pol_decision *out)
{
    if (evidence == NULL) {
        out->verdict = MR_POL_VERDICT_UNKNOWN;
        out->stop = MR_POL_STOP_TELEMETRY_MISSING;
        return 0;
    }
    if (evidence->mem_total == 0) {
        out->verdict = MR_POL_VERDICT_UNKNOWN;
        out->stop = MR_POL_STOP_TELEMETRY_MISSING;
        return 0;
    }
    uint64_t low = percent_of(evidence->mem_total, config->low_water_centi);
    out->water_mark_bytes = percent_of(evidence->mem_total,
                                       config->high_water_centi);

    /* Already at or above the target: nothing to do, and saying so is the
     * honest answer rather than clearing a healthy cache. */
    if (evidence->mem_available >= out->water_mark_bytes) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_TARGET_MET;
        return 0;
    }
    /* Scarcity. */
    if (evidence->mem_available >= low) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_NO_TRIGGER;
        return 0;
    }
    /* Sustained pressure. A single spike must not arm a reclaim. */
    if (evidence->psi_some_centi < config->psi_trigger_centi) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_NO_TRIGGER;
        return 0;
    }
    if (evidence->pressure_seen_ms < config->pressure_dwell_ms) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_NO_TRIGGER;
        return 0;
    }
    return 1;
}

int mr_pol_begin(const struct mr_pol_config *config,
                 struct mr_pol_state *state,
                 const struct mr_pol_evidence *evidence,
                 const struct mr_pol_scope *scopes, uint32_t scope_count,
                 struct mr_pol_decision *out)
{
    if (config == NULL || state == NULL || out == NULL) return 0;
    memset(out, 0, sizeof(*out));
    out->scope_index = -1;
    out->stop = MR_POL_STOP_NONE;
    out->verdict = MR_POL_VERDICT_IDLE;

    /* The user's cancel outranks everything, including missing telemetry: a
     * refusal to act on bad telemetry still respects "stop", but continuing
     * after an explicit cancel never does. Q18-B gave this stop a real branch
     * here; before, only its name existed. */
    if (evidence != NULL && evidence->cancelled != 0) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_CANCELLED;
        state->running = 0;
        return 0;
    }

    /* Swap-IN is the machine pulling pages back from swap right now. Taking
     * more away during swap-in competes directly with the I/O the user is
     * already paying for, and the pages we drop would likely be the next ones
     * pulled. This is an I/O-activity stop, not a pressure reading: it fires
     * on evidence of incoming page traffic even when PSI looks calm. */
    if (evidence != NULL && evidence->swapin_pages > 0) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_SWAPPING;
        state->running = 0;
        return 0;
    }

    if (!preconditions_met(config, evidence, out)) return 0;

    /* Q18-B, the explicit rule the instruction demands: high PSI is never a
     * licence to increase force. At or above the baseline ceiling the policy
     * does not start at all - it reduces to doing nothing, by definition the
     * minimum. The trigger precondition (psi_trigger_centi) asks for pressure
     * to justify acting; the baseline ceiling answers the opposite direction:
     * past this line the pressure itself is the problem and our writes would
     * add to it (measured on this host: starting at 7.32, our own batch drove
     * the peak to 12.89). Only down, never up. */
    if (config->psi_baseline_centi > 0 &&
        evidence->psi_some_centi >= config->psi_baseline_centi) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_PRESSURE_BASELINE;
        state->running = 0;
        return 0;
    }

    /* Per-process round spacing. Not the per-scope cooldown: this is the one
     * that stops a caller from looping the whole policy. */
    if (evidence->since_last_run_ms != 0 &&
        evidence->since_last_run_ms < config->cooldown_ms &&
        state->last_run_ms != 0) {
        out->stop = MR_POL_STOP_COOLDOWN;
        out->cooldown_active = 1;
        return 0;
    }

    uint64_t cold = 0;
    int64_t index = pick_scope(config, scopes, scope_count, evidence, &cold);

    if (index < 0) {
        /* Nothing enrolled has suitable cold pages. Before calling it a plain
         * "no target", check whether the enrolled scopes are dominated by
         * anonymous memory — that is the case the issue tells us to NAME and
         * not to escalate. */
        uint64_t anon_total = 0;
        uint64_t cold_total = 0;
        int64_t biggest_anon = -1;
        uint64_t biggest_anon_bytes = 0;
        for (uint32_t i = 0; i < scope_count; i++) {
            if (scopes[i].enrolled == 0 || scopes[i].readable == 0) continue;
            anon_total += scopes[i].anon_bytes;
            cold_total += scopes[i].inactive_file;
            if (scopes[i].anon_bytes > biggest_anon_bytes) {
                biggest_anon_bytes = scopes[i].anon_bytes;
                biggest_anon = (int64_t)i;
            }
        }
        if (anon_total > cold_total && biggest_anon >= 0) {
            out->verdict = MR_POL_VERDICT_ANON_BOUND;
            out->stop = MR_POL_STOP_NO_TARGET;
            out->scope_index = biggest_anon;
            out->anon_bytes = biggest_anon_bytes;
            return 0;
        }
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_NO_TARGET;
        return 0;
    }

    uint64_t request = request_for(config, state, cold);
    if (request == 0) {
        out->verdict = MR_POL_VERDICT_IDLE;
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        return 0;
    }

    out->verdict = MR_POL_VERDICT_RECLAIM;
    out->stop = MR_POL_STOP_NONE;
    out->scope_index = index;
    out->request_bytes = request;
    out->cold_file_bytes = cold;
    out->anon_bytes = scopes[index].anon_bytes;

    state->running = 1;
    state->last_run_ms = evidence->now_ms;
    state->available_at_start = evidence->mem_available;
    state->psi_at_start = evidence->psi_some_centi;
    return 1;
}

int mr_pol_continue(const struct mr_pol_config *config,
                    struct mr_pol_state *state,
                    const struct mr_pol_evidence *evidence,
                    const struct mr_pol_scope *scopes, uint32_t scope_count,
                    uint64_t refaulted, uint64_t avail_after,
                    uint32_t psi_after,
                    struct mr_pol_decision *out)
{
    if (config == NULL || state == NULL || out == NULL) return 0;
    memset(out, 0, sizeof(*out));
    out->scope_index = -1;
    out->stop = MR_POL_STOP_NONE;
    out->verdict = MR_POL_VERDICT_IDLE;

    if (evidence == NULL) {
        out->verdict = MR_POL_VERDICT_UNKNOWN;
        out->stop = MR_POL_STOP_TELEMETRY_MISSING;
        return 0;
    }

    /* Target reached. The run is over even if budget and pressure would allow
     * another batch: this is the "stop at the water mark" rule. */
    uint64_t high = percent_of(evidence->mem_total, config->high_water_centi);
    out->water_mark_bytes = high;
    if (high != 0 && avail_after >= high) {
        out->stop = MR_POL_STOP_TARGET_MET;
        state->running = 0;
        return 0;
    }

    /* What we just dropped came straight back. Clearing again would be fighting
     * the workload, so the round ends and the acting scope is cooled. */
    if (refaulted > 0) {
        out->stop = MR_POL_STOP_REFAULT;
        state->running = 0;
        return 0;
    }

    /* Pressure got worse during the run. Stop; do not push the curve. */
    if (psi_after >= config->psi_worse_centi || psi_after > state->psi_at_start) {
        out->stop = MR_POL_STOP_PRESSURE_WORSE;
        state->running = 0;
        return 0;
    }

    if (state->batches_issued >= config->max_batches) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }
    if (state->requested_this_round >= config->max_request_bytes) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }

    uint64_t cold = 0;
    int64_t index = pick_scope(config, scopes, scope_count, evidence, &cold);
    if (index < 0) {
        out->stop = MR_POL_STOP_NO_TARGET;
        state->running = 0;
        return 0;
    }

    uint64_t request = request_for(config, state, cold);
    if (request == 0) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }

    out->verdict = MR_POL_VERDICT_RECLAIM;
    out->scope_index = index;
    out->request_bytes = request;
    out->cold_file_bytes = cold;
    out->anon_bytes = scopes[index].anon_bytes;
    return 1;
}

/* The Q18-B batch-to-batch check. Order matters and is deliberate: the
 * cheapest, most irreversible reasons come first, and the Q14 checks keep
 * their original precedence inside this list so every old stop still fires in
 * the same cases it did before. */
int mr_pol_continue_ex(const struct mr_pol_config *config,
                       struct mr_pol_state *state,
                       const struct mr_pol_evidence *evidence,
                       const struct mr_pol_scope *scopes, uint32_t scope_count,
                       uint64_t refaulted, uint64_t avail_after,
                       uint32_t psi_after, uint32_t psi_peak_centi,
                       uint64_t swapin_pages, int64_t observed_gain_bytes,
                       struct mr_pol_decision *out)
{
    if (config == NULL || state == NULL || out == NULL) return 0;
    memset(out, 0, sizeof(*out));
    out->scope_index = -1;
    out->stop = MR_POL_STOP_NONE;
    out->verdict = MR_POL_VERDICT_IDLE;

    /* The user outranks the machine. An explicit cancel ends the round before
     * any of the telemetry reasons are even evaluated. */
    if (evidence != NULL && evidence->cancelled != 0) {
        out->stop = MR_POL_STOP_CANCELLED;
        state->running = 0;
        return 0;
    }

    /* Missing telemetry. A guard that cannot see must not act; this is the
     * same refusal mr_pol_continue makes, kept at the same precedence. */
    if (evidence == NULL) {
        out->verdict = MR_POL_VERDICT_UNKNOWN;
        out->stop = MR_POL_STOP_TELEMETRY_MISSING;
        state->running = 0;
        return 0;
    }

    /* Swap-in during the round. Pages flowing back in while we are taking
     * more away means the machine is fighting itself; our next write would
     * add a third competitor for the same I/O. */
    if (swapin_pages > 0) {
        out->stop = MR_POL_STOP_SWAPPING;
        state->running = 0;
        return 0;
    }

    /* Q18-B peak rule, the direct answer to the t6 measurement (PSI 7.32 ->
     * 12.89 inside one batch window). The between-batch AVERAGE can look
     * stable while individual writes spike the machine; only the peak sees
     * that. The threshold is configurable (psi_peak_rise_centi over the
     * round's own start reading) and it is one-directional by construction:
     * exceeding it stops the run, and no pressure reading anywhere in this
     * file ever widens the request, the batch count, or the budget. High
     * pressure only ever reduces what we do, never increases it. */
    if (config->psi_peak_rise_centi > 0 &&
        psi_peak_centi >= state->psi_at_start &&
        psi_peak_centi - state->psi_at_start >= config->psi_peak_rise_centi) {
        out->stop = MR_POL_STOP_PRESSURE_PEAK;
        state->running = 0;
        return 0;
    }

    /* No marginal benefit. A full batch that leaves the machine with nothing
     * measurable to show has answered the question "is there more where that
     * came from" - no. Continuing would only generate EAGAINs, heat, and the
     * appearance of progress. The zero-write controls measured on this host
     * drift +14..+260 MiB on their own, so this deliberately requires the
     * scoped delta, not the whole-machine available reading, to say "nothing
     * came back". A negative gain (the machine ended up fuller) stops for the
     * same reason with the same name. */
    if (observed_gain_bytes <= 0 && state->batches_issued > 0) {
        out->stop = MR_POL_STOP_NO_GAIN;
        state->running = 0;
        return 0;
    }

    /* Everything below this line is the Q14 continue contract, unchanged:
     * target, refault, worsening average pressure, ceilings, next target. */
    uint64_t high = percent_of(evidence->mem_total, config->high_water_centi);
    out->water_mark_bytes = high;
    if (high != 0 && avail_after >= high) {
        out->stop = MR_POL_STOP_TARGET_MET;
        state->running = 0;
        return 0;
    }

    if (refaulted > 0) {
        out->stop = MR_POL_STOP_REFAULT;
        state->running = 0;
        return 0;
    }

    if (psi_after >= config->psi_worse_centi || psi_after > state->psi_at_start) {
        out->stop = MR_POL_STOP_PRESSURE_WORSE;
        state->running = 0;
        return 0;
    }

    if (state->batches_issued >= config->max_batches) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }
    if (state->requested_this_round >= config->max_request_bytes) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }

    uint64_t cold = 0;
    int64_t index = pick_scope(config, scopes, scope_count, evidence, &cold);
    if (index < 0) {
        out->stop = MR_POL_STOP_NO_TARGET;
        state->running = 0;
        return 0;
    }

    uint64_t request = request_for(config, state, cold);
    if (request == 0) {
        out->stop = MR_POL_STOP_BUDGET_SPENT;
        state->running = 0;
        return 0;
    }

    out->verdict = MR_POL_VERDICT_RECLAIM;
    out->scope_index = index;
    out->request_bytes = request;
    out->cold_file_bytes = cold;
    out->anon_bytes = scopes[index].anon_bytes;
    return 1;
}

void mr_pol_cool_scope(struct mr_pol_scope *scope, uint64_t now_ms,
                       uint64_t cooldown_ms)
{
    if (scope == NULL) return;
    scope->cooldown_until_ms = now_ms + cooldown_ms;
}

const char *mr_pol_scope_skip_reason(const struct mr_pol_config *config,
                                     const struct mr_pol_scope *scope,
                                     const struct mr_pol_evidence *evidence)
{
    if (scope == NULL) return "absent";
    if (scope->enrolled == 0) return "not_enrolled";
    if (scope->readable == 0) return "unreadable";
    if (scope->inactive_file == 0) return "no_cold_pages";
    if (scope->cooldown_until_ms != 0 && evidence != NULL &&
        evidence->now_ms < scope->cooldown_until_ms)
        return "cooldown";
    if (config != NULL && scope->file_bytes > 0 &&
        config->refault_budget_centi > 0) {
        uint64_t allowed = percent_of(scope->file_bytes,
                                      config->refault_budget_centi);
        if (scope->refault_file > allowed) return "refaulting";
    }
    if (scope->active_file > 0 &&
        scope->inactive_file < scope->active_file / 8ull)
        return "active_working_set";
    return "candidate";
}

const char *mr_pol_stop_name(int64_t stop)
{
    switch (stop) {
    case MR_POL_STOP_NONE: return "none";
    case MR_POL_STOP_TARGET_MET: return "target_met";
    case MR_POL_STOP_REFAULT: return "refault";
    case MR_POL_STOP_PRESSURE_WORSE: return "pressure_worse";
    case MR_POL_STOP_TELEMETRY_MISSING: return "telemetry_missing";
    case MR_POL_STOP_CANCELLED: return "cancelled";
    case MR_POL_STOP_COOLDOWN: return "cooldown";
    case MR_POL_STOP_NO_TRIGGER: return "no_trigger";
    case MR_POL_STOP_BUDGET_SPENT: return "budget_spent";
    case MR_POL_STOP_NO_TARGET: return "no_target";
    case MR_POL_STOP_PRESSURE_BASELINE: return "pressure_baseline";
    case MR_POL_STOP_PRESSURE_PEAK: return "pressure_peak";
    case MR_POL_STOP_SWAPPING: return "swapping";
    case MR_POL_STOP_NO_GAIN: return "no_gain";
    default: return "invalid";
    }
}

const char *mr_pol_verdict_name(int64_t verdict)
{
    switch (verdict) {
    case MR_POL_VERDICT_IDLE: return "idle";
    case MR_POL_VERDICT_RECLAIM: return "reclaim";
    case MR_POL_VERDICT_ANON_BOUND: return "anon_bound";
    case MR_POL_VERDICT_UNKNOWN: return "unknown";
    default: return "invalid";
    }
}

/* ---- D2 strategy B: pressure-adaptive batch review (pure) ------------- */

/* Yield of one batch, in the file_moved/requested ratio, expressed in
 * hundredths of a percent so it shares the centi scale of every other
 * threshold in this file. Overflow-safe: both sides are scaled before the
 * division, and a zero request is treated as full yield (nothing was asked,
 * so nothing can disappoint). */
static uint32_t step_yield_centi(uint64_t moved, uint64_t requested)
{
    if (requested == 0) return 10000u;
    if (moved == 0) return 0;
    if (moved > UINT64_MAX / 10000ull) return 10000u;
    uint64_t ratio = (moved * 10000ull) / requested;
    return ratio > 10000ull ? 10000u : (uint32_t)ratio;
}

int mr_pol_adaptive_review(const struct mr_pol_adaptive_step *step,
                           uint64_t *next_batch_bytes)
{
    if (next_batch_bytes != NULL) *next_batch_bytes = 0;
    if (step == NULL) return MR_POL_ADAPT_STOP_PRESSURE;

    /* 1. Absolute pressure ceiling on the WHOLE-MACHINE reading (Issue #33:
     * this verdict is decided by psi_now vs psi_stop alone). The Q18-B
     * lesson in its sharpest form: past this line our writes are part of the
     * problem, and no yield number can buy permission to continue. */
    if (step->psi_stop_centi > 0 && step->psi_now_centi >= step->psi_stop_centi)
        return MR_POL_ADAPT_STOP_PRESSURE;

    /* 2. Refault inside the step. These are pages the user touched again
     * within one batch window -- direct evidence the step took working set,
     * and more irreversible the longer it continues. */
    if (step->refault_limit_bytes > 0 &&
        step->refault_delta_bytes > step->refault_limit_bytes)
        return MR_POL_ADAPT_STOP_REFAULT;

    /* 3. Low yield. Only judged on real batches: a zero-byte request has no
     * yield to disappoint anyone with. Measured on this host (Q14 line B,
     * live control runs) whole-machine readings drift on their own, so the
     * ratio uses the scoped file delta, not a global counter. */
    if (step->batch_requested_bytes > 0 && step->min_yield_centi > 0 &&
        step_yield_centi(step->file_moved_bytes,
                         step->batch_requested_bytes) < step->min_yield_centi)
        return MR_POL_ADAPT_STOP_LOW_YIELD;

    /* 4. Issue #33: the relative rise guard is a LOCAL-PSI decision. First
     * the fail-closed branch: with the guard armed, a missing target-cgroup
     * reading (-1) stops the round under its own name. The whole-machine
     * delta is never consulted as a substitute - ambient machine pressure
     * swings (R4: 19-81% on an idle host) are exactly what this guard must
     * not be allowed to mistake for our own step's cost. */
    if (step->psi_rise_centi > 0 &&
        (step->psi_local_now_centi < 0 || step->psi_local_round_start_centi < 0))
        return MR_POL_ADAPT_STOP_LOCAL_UNAVAILABLE;

    /* 5. Local pressure rise past the guard halves the next batch. Shrinking
     * is the only adaptive direction this review permits; a rise is not yet
     * an objection (that is the whole-machine ceiling above) but it is a
     * warning about the scope we just touched, and the loop must obey it
     * before the next write, not after it. Never enlarges; floors at
     * batch_min. The whole-machine round-start/now pair is deliberately NOT
     * part of this comparison (Issue #33 regression: global drift must not
     * shrink a batch). */
    uint64_t next = step->batch_current_bytes;
    if (step->psi_rise_centi > 0 &&
        step->psi_local_now_centi - step->psi_local_round_start_centi >=
            (int32_t)step->psi_rise_centi) {
        next = step->batch_current_bytes / 2ull;
        if (next < step->batch_min_bytes) next = step->batch_min_bytes;
        if (next_batch_bytes != NULL) *next_batch_bytes = next;
        return MR_POL_ADAPT_SHRINK;
    }

    if (next_batch_bytes != NULL) *next_batch_bytes = next;
    return MR_POL_ADAPT_CONTINUE;
}

const char *mr_pol_adapt_name(int64_t verdict)
{
    switch (verdict) {
    case MR_POL_ADAPT_CONTINUE: return "continue";
    case MR_POL_ADAPT_SHRINK: return "shrink";
    case MR_POL_ADAPT_STOP_REFAULT: return "stop_refault";
    case MR_POL_ADAPT_STOP_PRESSURE: return "stop_pressure";
    case MR_POL_ADAPT_STOP_LOW_YIELD: return "stop_low_yield";
    case MR_POL_ADAPT_STOP_LOCAL_UNAVAILABLE:
        return "stop_local_unavailable";
    default: return "invalid";
    }
}

/* ---- R7: cost-guard reviews and the dynamic batch-start table (pure) --- */

const char *mr_pol_guard_name(int64_t verdict)
{
    switch (verdict) {
    case MR_POL_GUARD_OK: return "ok";
    case MR_POL_GUARD_STOP: return "stop";
    case MR_POL_GUARD_UNAVAILABLE: return "unavailable";
    default: return "invalid";
    }
}

int mr_pol_zram_cost_review(int64_t compr_delta_bytes, uint64_t limit_bytes)
{
    /* Disabled: the documented gap, never a passed check. */
    if (limit_bytes == 0) return MR_POL_GUARD_OK;
    /* Exactly -1 is the unavailable sentinel the executor passes through
     * from its reader. Fail closed: an uncountable cost is not a zero
     * cost. Any other negative delta is a real measurement (compression
     * shrank during the round) and cannot be over the cap. */
    if (compr_delta_bytes == -1) return MR_POL_GUARD_UNAVAILABLE;
    if (compr_delta_bytes < 0) return MR_POL_GUARD_OK;
    /* "超过" is strict: AT the cap is still within limits. */
    if ((uint64_t)compr_delta_bytes > limit_bytes) return MR_POL_GUARD_STOP;
    return MR_POL_GUARD_OK;
}

int mr_pol_swap_io_review(int64_t pages_delta, int64_t window_ms,
                          uint64_t limit_pages_per_s)
{
    if (limit_pages_per_s == 0) return MR_POL_GUARD_OK;
    if (pages_delta == -1 || window_ms < 0) return MR_POL_GUARD_UNAVAILABLE;
    /* No swap traffic (or a net decrease) cannot be over the cap. */
    if (pages_delta <= 0) return MR_POL_GUARD_OK;
    /* A window the monotonic clock could not resolve is rated against
     * one millisecond: the rate is inflated, the guard can only stop
     * sooner. Never a division by zero, never a free pass. */
    uint64_t ms = window_ms == 0 ? 1u : (uint64_t)window_ms;
    uint64_t rate = (uint64_t)pages_delta * 1000ull / ms;
    if (rate > limit_pages_per_s) return MR_POL_GUARD_STOP;
    return MR_POL_GUARD_OK;
}

int mr_pol_batch_start_probe(uint64_t probe_requested_bytes,
                             uint64_t probe_moved_bytes,
                             uint64_t batch_min_bytes,
                             uint64_t *next_batch_bytes,
                             int32_t *tightened)
{
    if (next_batch_bytes != NULL) *next_batch_bytes = 0;
    if (tightened != NULL) *tightened = 0;
    if (probe_requested_bytes == 0 || batch_min_bytes == 0) return -1;

    /* Cap at 100%: a concurrent allocation shrinking the scope for its
     * own reasons must not read as an acceptance over 100%. */
    if (probe_moved_bytes > probe_requested_bytes)
        probe_moved_bytes = probe_requested_bytes;
    uint64_t rate = probe_moved_bytes * 10000ull / probe_requested_bytes;

    uint64_t next;
    if (rate >= 8000ull) {
        next = batch_min_bytes * 4ull;
    } else if (rate >= 4000ull) {
        next = batch_min_bytes * 2ull;
    } else {
        next = batch_min_bytes;
        if (tightened != NULL) *tightened = 1;
    }
    if (next_batch_bytes != NULL) *next_batch_bytes = next;
    return 0;
}
