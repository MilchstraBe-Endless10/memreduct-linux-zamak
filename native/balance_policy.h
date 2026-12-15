/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Conditional default balanced policy (Issue #12, Q14 line B).
 *
 * What this file is: the decision layer that stands between the default
 * "clean" button and the reclaim backend. It answers one question per round —
 * "may the next batch be issued, and against which scopes?" — and it is the
 * only thing allowed to answer it.
 *
 * What this file is NOT: it performs no I/O, opens no file, writes no cgroup.
 * Every input arrives in structs and every output is a plain value, so the
 * whole branch surface can be driven from an injected fixture without a real
 * cgroup anywhere near it.
 *
 * The scope rule (the point of the whole exercise)
 * ------------------------------------------------
 * The target scope is the set of applications the user explicitly enrolled.
 * It is NOT the machine (global drop_caches), and it is NOT the user session
 * as a whole. Measured on the target host, the session slice held anon 86 MiB
 * against file 24 MiB while a single app scope held 74 MiB of file pages, 71
 * MiB of them inactive: the reclaimable material is concentrated in a few
 * apps, and the unreclaimable material is concentrated in different ones.
 * Reaching for the session would mix the two.
 *
 * The cold-page rule
 * ------------------
 * File bytes are not cold bytes. A scope is a candidate only when its
 * INACTIVE file pages carry real weight; a scope whose file charge is mostly
 * active is a scope in use, and asking the kernel to take those pages back is
 * how a "clean" button turns into a refault generator. This is why eligibility
 * is computed from inactive/active file and refault history, never from the
 * total file counter.
 *
 * The anon rule
 * -------------
 * When growth comes from anonymous memory or from repeated swap-in, this
 * policy names the contributing scope and DOES NOT escalate. It never asks for
 * anonymous pageout, and it never turns "reclaim more" into a way to push the
 * curve down: repeated PAGEOUT of a live anon working set is exactly the
 * thrash it would be trying to hide.
 *
 * The depth rule
 * --------------
 * Deep clean stays a manual, explicitly chosen action. Nothing here arms it,
 * schedules it, or reaches it as a fallback.
 */
#ifndef MEMREDUCT_BALANCE_POLICY_H
#define MEMREDUCT_BALANCE_POLICY_H

#include <stdint.h>

/* Why the policy refused to issue a batch. Every one of these is a stop, not a
 * retry hint: the round ends and the caller reports the reason. */
enum mr_pol_stop {
    MR_POL_STOP_NONE = 0,
    MR_POL_STOP_TARGET_MET = 1,       /* the requested water mark is reached */
    MR_POL_STOP_REFAULT = 2,          /* pages we just dropped came straight back */
    MR_POL_STOP_PRESSURE_WORSE = 3,   /* PSI grew during the run */
    MR_POL_STOP_TELEMETRY_MISSING = 4,/* a source we need cannot be read */
    MR_POL_STOP_CANCELLED = 5,        /* the user cancelled */
    MR_POL_STOP_COOLDOWN = 6,         /* this scope refaulted recently */
    MR_POL_STOP_NO_TRIGGER = 7,       /* one of the three preconditions failed */
    MR_POL_STOP_BUDGET_SPENT = 8,     /* the per-round batch ceiling is reached */
    MR_POL_STOP_NO_TARGET = 9,        /* nothing enrolled, or nothing suitable */
    /* Q18-B additions. Each one is a stop the interface must be able to name:
     * a cleaner that cannot say WHY it stopped will be pressed to continue
     * exactly when continuing is the harmful choice. */
    MR_POL_STOP_PRESSURE_BASELINE = 10, /* PSI was already high before we did anything */
    MR_POL_STOP_PRESSURE_PEAK = 11,     /* the PSI peak rose past the baseline band */
    MR_POL_STOP_SWAPPING = 12,          /* pages are being swapped IN right now */
    MR_POL_STOP_NO_GAIN = 13            /* the machine gave back nothing measurable */
};

/* What the policy decided the round is about. Reported so the interface can
 * explain itself instead of showing a bare number. */
enum mr_pol_verdict {
    MR_POL_VERDICT_IDLE = 0,          /* no trigger: do nothing */
    MR_POL_VERDICT_RECLAIM = 1,       /* file-only, batched, against enrolled scopes */
    MR_POL_VERDICT_ANON_BOUND = 2,    /* growth is anonymous: name it, do not escalate */
    MR_POL_VERDICT_UNKNOWN = 3        /* telemetry missing: refuse to act */
};

/* One enrolled application scope, as the caller measured it. The policy never
 * reads these itself. */
struct mr_pol_scope {
    int32_t enrolled;        /* 1 = the user explicitly included this app */
    int32_t readable;        /* 0 = memory.stat could not be read */
    uint64_t file_bytes;     /* memory.stat "file" — billing, NOT coldness */
    uint64_t active_file;    /* memory.stat "active_file" */
    uint64_t inactive_file;  /* memory.stat "inactive_file" — the reclaim source */
    uint64_t anon_bytes;     /* memory.stat "anon" */
    uint64_t refault_file;   /* workingset_refault_file, cumulative */
    uint64_t cooldown_until_ms; /* set when this scope refaulted recently */
};

/* Machine-side evidence for one round. */
struct mr_pol_evidence {
    uint64_t now_ms;
    uint64_t mem_total;
    uint64_t mem_available;
    /* PSI some-stall, hundredths of a percent, over the sample window. */
    uint32_t psi_some_centi;
    /* How long the pressure has been continuously observed. The policy refuses
     * to act on a single spiky sample. */
    uint64_t pressure_seen_ms;
    /* Seconds since the last round in this process, 0 when none. */
    uint64_t since_last_run_ms;
    /* Q18-B: whole-machine swap-IN pages since the previous sample (pswpin
     * delta). A positive delta means the machine is busy pulling pages BACK
     * from swap - the opposite of a good moment to take more away. 0 is the
     * honest "no swap-in observed"; a source that cannot be read reports 0
     * with readable=0 semantics upstream, never a made-up activity number. */
    uint64_t swapin_pages;
    /* Q18-B: the user asked to cancel. Named in the evidence so the policy -
     * the only layer allowed to answer "may the next batch go out" - is also
     * the layer that sees the request. */
    int32_t cancelled;
};

/* Conservative defaults. Every one of these is a placeholder chosen so the
 * policy is quiet on a healthy machine, not a measured optimum: the calibrating
 * numbers come from line A's replay data and are expected to move these. The
 * struct is the calibration interface — a caller may overwrite any field. */
struct mr_pol_config {
    uint32_t low_water_centi;        /* available below this = not enough */
    uint32_t high_water_centi;       /* reaching this ends the run */
    uint32_t psi_trigger_centi;      /* sustained stall needed to start */
    uint32_t psi_worse_centi;        /* stall above this = stop, do not push */
    uint64_t pressure_dwell_ms;      /* pressure must persist this long */
    uint64_t cooldown_ms;            /* per-scope pause after a refault */
    uint64_t batch_bytes;            /* size of one reclaim write */
    uint32_t max_batches;            /* per-round batch ceiling */
    uint64_t max_request_bytes;      /* per-round request ceiling */
    uint32_t cold_fraction_centi;    /* share of inactive_file we may ask for */
    uint32_t refault_budget_centi;   /* refault/file ratio that marks a scope hot */
    /* Q18-B calibration knobs. All three implement one principle measured on
     * this host: high pressure is a reason to do LESS, never a licence to do
     * more. */
    uint32_t psi_baseline_centi;     /* at/above this, refuse to start (15%=1500) */
    uint32_t psi_peak_rise_centi;    /* peak over baseline this big stops (8pp=800) */
    uint32_t refault_penalty_centi;  /* cold-score discount per refault ratio unit */
};

/* Per-scope memory the caller owns. Nothing here is global, so two windows
 * cannot share a cooldown. */
struct mr_pol_state {
    uint64_t last_run_ms;
    uint32_t batches_issued;
    uint64_t requested_this_round;
    uint64_t available_at_start;
    uint32_t psi_at_start;
    int32_t running;
};

struct mr_pol_decision {
    int64_t verdict;
    int64_t stop;
    /* The scope index to act on next, or -1. Only one scope per round: the
     * point of the batch loop is that it can stop between writes. */
    int64_t scope_index;
    uint64_t request_bytes;
    uint64_t cold_file_bytes;   /* the candidate's inactive_file */
    uint64_t anon_bytes;        /* the candidate's anon, for the report */
    uint64_t water_mark_bytes;  /* what "enough" means for this round */
    int32_t cooldown_active;
};

void mr_pol_config_default(struct mr_pol_config *out);
void mr_pol_state_init(struct mr_pol_state *state);

/* Start a round. Returns 1 when a batch may be issued, 0 otherwise; the
 * decision always carries the reason either way. */
int mr_pol_begin(const struct mr_pol_config *config,
                 struct mr_pol_state *state,
                 const struct mr_pol_evidence *evidence,
                 const struct mr_pol_scope *scopes, uint32_t scope_count,
                 struct mr_pol_decision *out);

/* Called after a batch finished, with what actually moved. Returns 1 when the
 * next batch may be issued. `refaulted` is the number of pages this run's own
 * scopes refaulted since the batch started; `avail_after` and `psi_after` are
 * the fresh readings. A scope index of the same value continues that scope;
 * -1 means "pick the next one". */
int mr_pol_continue(const struct mr_pol_config *config,
                    struct mr_pol_state *state,
                    const struct mr_pol_evidence *evidence,
                    const struct mr_pol_scope *scopes, uint32_t scope_count,
                    uint64_t refaulted, uint64_t avail_after,
                    uint32_t psi_after,
                    struct mr_pol_decision *out);

/* Q18-B: the batch-to-batch stop check with a peak, swap-in and gain
 * transcript. Same contract as mr_pol_continue, plus three inputs the old
 * signature could not carry:
 *   psi_peak_centi - the highest PSI seen since the round started. The
 *     between-batch average can stay flat while one write spiked the machine;
 *     t6's live run (PSI 7.32 -> 12.89 within one batch window) is the reason
 *     this input exists. A peak rising past the configured band above the
 *     round's own baseline is a conservative stop, and high PSI NEVER widens
 *     what we may do next - it only ends the run sooner.
 *   swapin_pages   - whole-machine pswpIN delta since the last batch. Swap-in
 *     is the machine pulling pages back: the exact opposite of a good moment
 *     to take more away, and it is I/O the user is already paying for.
 *   observed_gain_bytes - what the machine actually gave back so far this
 *     round (scoped file delta, the honest measure). Zero or negative after a
 *     full batch is "no marginal benefit": continuing would only generate
 *     EAGAINs and pressure, so the round ends with that named reason. */
int mr_pol_continue_ex(const struct mr_pol_config *config,
                       struct mr_pol_state *state,
                       const struct mr_pol_evidence *evidence,
                       const struct mr_pol_scope *scopes, uint32_t scope_count,
                       uint64_t refaulted, uint64_t avail_after,
                       uint32_t psi_after, uint32_t psi_peak_centi,
                       uint64_t swapin_pages, int64_t observed_gain_bytes,
                       struct mr_pol_decision *out);

/* Mark a scope as refaulting so the next round leaves it alone until the
 * cooldown expires. Also the hook a caller uses when it observes a healthy
 * cache being rebuilt rather than genuinely cold pages. */
void mr_pol_cool_scope(struct mr_pol_scope *scope, uint64_t now_ms,
                       uint64_t cooldown_ms);

/* Why a scope was not chosen, for the picker's detail line. Returns a stable
 * name; never NULL. */
const char *mr_pol_scope_skip_reason(const struct mr_pol_config *config,
                                     const struct mr_pol_scope *scope,
                                     const struct mr_pol_evidence *evidence);

/* Stable names. Never NULL. */
const char *mr_pol_stop_name(int64_t stop);
const char *mr_pol_verdict_name(int64_t verdict);

/* ---- D2 strategy B: pressure-adaptive batch review (pure) -------------
 *
 * Strategy A (file-first scoped reclaim) needs no new decision code: it is
 * the existing backend run under the existing config. Strategy B asks the
 * question per batch instead: "did that step pay for itself, and how big may
 * the next step be". Like the rest of this file the answer is a pure
 * function of measured values handed in; no file is opened, no clock is
 * read, so every branch is testable without a cgroup.
 *
 * The verdict precedence mirrors the Q14/Q18-B one: the cheapest, most
 * irreversible reason wins, and no verdict anywhere here ever enlarges a
 * batch. Pressure only ever shrinks or stops.
 *
 * Issue #33 (D2 local-PSI guard) splits the two pressure jobs that used to
 * share one signal:
 *   - the WHOLE-MACHINE PSI reading (psi_round_start/psi_now) now feeds only
 *     the absolute ceiling: above psi_stop the round ends, no matter what.
 *     Whole-machine relative drift (R4 measured 19-81% ambient PSI swings on
 *     an idle host) no longer shrinks a batch — the machine's background
 *     stall is not evidence that OUR step was too big.
 *   - the TARGET-cgroup local PSI (memory.pressure some avg10 of the scope
 *     we are reclaiming) feeds the relative guard: a local rise past
 *     psi_rise halves the next batch. Missing local readings fail CLOSED:
 *     a guard we cannot see is a guard that must not be bypassed, so the
 *     round stops with a named reason instead of trusting the machine-wide
 *     substitute.
 */
enum mr_pol_adapt {
    MR_POL_ADAPT_CONTINUE = 0,     /* keep the current batch size */
    MR_POL_ADAPT_SHRINK = 1,       /* continue, next batch half the size */
    MR_POL_ADAPT_STOP_REFAULT = 2, /* pages came straight back: stop */
    /* Issue #33: the name keeps its historical spelling, but the meaning is
     * now exactly "whole-machine absolute stop" — this verdict is decided
     * ONLY by psi_now vs psi_stop, never by a relative rise on either
     * signal. */
    MR_POL_ADAPT_STOP_PRESSURE = 3,/* whole-machine absolute ceiling: stop */
    MR_POL_ADAPT_STOP_LOW_YIELD = 4,/* step cost not worth it: stop */
    /* Issue #33: the local rise guard is armed but the local PSI reading is
     * missing (-1). Fail closed: the next batch is not issued, and the
     * whole-machine delta is NOT accepted as a substitute. */
    MR_POL_ADAPT_STOP_LOCAL_UNAVAILABLE = 5
};

struct mr_pol_adaptive_step {
    /* PSI some-rate readings, in hundredths of a percent. */
    uint32_t psi_round_start_centi; /* when this round began */
    uint32_t psi_now_centi;         /* after the latest batch */
    uint32_t psi_stop_centi;        /* absolute ceiling: stop, never push */
    uint32_t psi_rise_centi;        /* rise over round start: shrink batch */
    /* workingset_refault_file delta of the latest batch, in bytes. */
    uint64_t refault_delta_bytes;
    uint64_t refault_limit_bytes;
    /* What the batch actually moved: the scoped file-charge delta, in
     * bytes. The honest measure; the accepted byte count is not. */
    uint64_t file_moved_bytes;
    uint64_t batch_requested_bytes;
    /* Minimum acceptable yield, in hundredths of a percent of the requested
     * batch size. A full batch that moved less stops the round. */
    uint32_t min_yield_centi;
    /* Current and floor batch sizes. Shrinking stops at the floor; growing
     * does not exist in this review. */
    uint64_t batch_current_bytes;
    uint64_t batch_min_bytes;
    /* Issue #33: target-cgroup local PSI (memory.pressure some avg10 of the
     * reclaimed scope), in hundredths of a percent, sampled at round start
     * and after the latest batch. -1 = the reading is unavailable; with the
     * rise guard armed that is a stop, never a zero and never a whole-machine
     * substitution. Appended at the end so the existing field order is
     * stable for every existing consumer. */
    int32_t psi_local_round_start_centi;
    int32_t psi_local_now_centi;
};

/* Review one completed batch. next_batch_bytes receives the size the next
 * batch may use (only meaningful for CONTINUE/SHRINK). Returns an
 * enum mr_pol_adapt value. */
int mr_pol_adaptive_review(const struct mr_pol_adaptive_step *step,
                           uint64_t *next_batch_bytes);

const char *mr_pol_adapt_name(int64_t verdict);

/* ---- R7: cost-guard reviews and the dynamic batch-start table (pure) ---
 *
 * Like mr_pol_adaptive_review, these are pure functions the executor's
 * batch loop calls with measured values; no file, no clock, no cgroup.
 * Every one of them can only STOP a run or leave it alone — none can
 * start a run, enlarge a batch or widen any existing gate.
 *
 * Verdicts:
 *   MR_POL_GUARD_OK          within limit, or the guard is disabled (0)
 *   MR_POL_GUARD_STOP        over the limit: the run ends, named
 *   MR_POL_GUARD_UNAVAILABLE the reading is missing while the guard is
 *                            armed: fail closed, the run ends, named.
 *                            A missing reading is unknown, never 0 —
 *                            the R5 local-PSI discipline, extended to
 *                            the two cost signals. */
enum mr_pol_guard {
    MR_POL_GUARD_OK = 0,
    MR_POL_GUARD_STOP = 1,
    MR_POL_GUARD_UNAVAILABLE = 2
};

/* zram cost guard: is the round's cumulative compr_data_size growth over
 * the configured cap? `compr_delta_bytes` of exactly -1 means the reading
 * was unavailable (the sentinel the executor passes through); any other
 * negative delta is a real answer — compression can SHRINK during a run
 * — and is within limits by definition. limit 0 disables the guard. */
int mr_pol_zram_cost_review(int64_t compr_delta_bytes,
                            uint64_t limit_bytes);

/* swap I/O guard: is the swap-in+out page rate over the configured cap?
 * `pages_delta` is the pswpin+pswpout delta across the batch window;
 * -1 means the reading was unavailable. A window the clock could not
 * resolve (<= 0) is rated against one millisecond: conservative, since
 * a sub-millisecond window inflates the rate and can only stop sooner. */
int mr_pol_swap_io_review(int64_t pages_delta, int64_t window_ms,
                          uint64_t limit_pages_per_s);

/* Dynamic batch start (contract §2.2): derive the first REAL batch size
 * from the probe batch's measured acceptance. The probe ran at
 * batch_min_bytes and moved `probe_moved_bytes` of file charge (the
 * honest kernel-observed measure, not the byte count the write took).
 *
 *   acceptance >= 80%%  -> next batch = 4 x batch_min
 *   40%%..80%%          -> next batch = 2 x batch_min
 *   < 40%%              -> next batch = batch_min, and *tightened = 1:
 *                            the caller must run STRICTER from here on
 *                            (the executor doubles its effective
 *                            min-yield floor, capped at 100%%; a
 *                            disabled floor stays disabled).
 *
 * Batches still never grow after this one derivation — the probe is the
 * single sanctioned size-up in the whole loop. Returns 0 with the next
 * size in *next_batch_bytes, or -1 on a malformed probe (zero request,
 * zero floor). An unreadable counter is NOT -1 here: the executor
 * reports unknown acceptance and applies the conservative <40%% row. */
int mr_pol_batch_start_probe(uint64_t probe_requested_bytes,
                             uint64_t probe_moved_bytes,
                             uint64_t batch_min_bytes,
                             uint64_t *next_batch_bytes,
                             int32_t *tightened);

const char *mr_pol_guard_name(int64_t verdict);

#endif /* MEMREDUCT_BALANCE_POLICY_H */
