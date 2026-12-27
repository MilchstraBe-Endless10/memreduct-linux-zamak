/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 unified smart-reclaim scheduler (Agent C), R9.2 safety fixes.
 *
 * One registry, several reclaim mechanisms, one decision per round. The
 * scheduler picks WHICH mechanism to spend the round's budget on; it does not
 * replace the existing balance engine — the file-first mechanism delegates to
 * balance_reclaim.c unchanged.
 *
 * Registration rules (R9 task):
 *  - every mechanism declares its own permission surface, budget ceiling,
 *    stop conditions and estimate function;
 *  - a mechanism whose gate answers 0 is skipped, never asked;
 *  - one (mechanism, scope) pair is consumed at most once per round, so two
 *    mechanisms cannot double-reclaim the same candidate;
 *  - requested bytes are never reported as freed: the result separates
 *    requested / accepted / observed machine delta;
 *  - request acceptance below the floor stops the round (accepted/requested
 *    is request acceptance, NOT measured physical reclaim);
 *  - worsening pressure stops the round using a real post-operation sample;
 *  - cooperative targets are selected explicitly from the enumerated app
 *    scopes and only after endpoint identity verification; there is no
 *    broadcast/expansion to other apps;
 *  - the PAGEOUT helper is deliberately NOT a registered mechanism here
 *    (M1 stays opt-in and out of this scheduler).
 */
#ifndef MEMREDUCT_SCHEDULER_H
#define MEMREDUCT_SCHEDULER_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum mr_sched_mech {
    MR_SCHED_NONE = 0,
    MR_SCHED_SCOPE_FILE_FIRST = 1, /* existing engine: per-scope, swappiness=0 */
    MR_SCHED_SCOPE_SLAB = 2,       /* same write, cold estimate includes the
                                      scope's slab_reclaimable (R9 Agent A) */
    MR_SCHED_APP_COOP = 3,         /* cooperative trim over the app's own
                                      verified opted-in socket (R9 Agent B) */
    MR_SCHED_GLOBAL_PAGECACHE = 4, /* M0 privileged helper, drop_caches=1 */
    MR_SCHED_GLOBAL_SLAB = 5,      /* privileged drop_caches=2 backend: code
                                      and tests exist; the policy file and
                                      install wiring stay unshipped until the
                                      Owner separately approves real global
                                      slab reclaim */
    MR_SCHED_SCOPE_ANON = 6        /* R12: per-scope anonymous reclaim to
                                      ZRAM/swap via memory.reclaim with
                                      swappiness > 0; default-off, opt-in */
};

/* Why the round refused to start or stopped mid-way. */
enum mr_sched_stop {
    MR_SCHED_STOP_NONE = 0,
    MR_SCHED_STOP_NO_MECHANISM = 1,   /* every gate answered 0 */
    MR_SCHED_STOP_NO_CANDIDATE = 2,   /* estimates all zero / no safe target */
    MR_SCHED_STOP_BUDGET = 3,         /* round budget spent */
    MR_SCHED_STOP_LOW_ACCEPT = 4,     /* accepted/requested below floor
                                         (request acceptance, not physical) */
    MR_SCHED_STOP_PRESSURE_WORSE = 5,
    MR_SCHED_STOP_COOLDOWN = 6,
    MR_SCHED_STOP_APP_UNSUPPORTED = 7, /* no verified opted-in target */
    MR_SCHED_STOP_ANON_GUARD = 8       /* R12: anon reclaim refused by its
                                          ZRAM/PSI/refault/swap guard */
};

/* One candidate scope, read by the scheduler's own slim reader. */
struct mr_sched_scope {
    char name[128];
    int64_t file_bytes;
    int64_t active_file;
    int64_t inactive_file;
    int64_t slab_reclaimable;
    int64_t anon_bytes;
    int64_t inactive_anon;
    uint64_t cooldown_until_ms;
};

/* Machine evidence for one round (stock + what the caller measured). */
struct mr_sched_evidence {
    uint64_t now_ms;
    uint64_t mem_available;      /* bytes, from /proc/meminfo */
    uint32_t psi_some_centi;     /* machine some-stall */
    uint64_t pswpin;             /* cumulative vmstat */
    uint64_t user_uid;
};

struct mr_sched_config {
    uint64_t round_budget;       /* bytes this round may request in total */
    uint64_t max_request;        /* per-mechanism ceiling */
    uint32_t psi_stop_centi;     /* absolute machine ceiling */
    uint32_t psi_rise_stop_centi;/* stop if post-op psi grew by this much */
    uint32_t min_accept_percent; /* accepted/requested floor (0 = off);
                                     request acceptance, NOT physical reclaim */
    uint32_t slab_fraction_percent; /* how much slab_reclaimable counts (50) */
    uint64_t cooldown_ms;
    int32_t slab_enabled;        /* R9.1 Task A: default 0 — the scope-slab
                                    write could not be attributed to real
                                    reclaim on this kernel (EAGAIN + kernel
                                    self-reclaim), so it lost its default
                                    candidate claim; opt-in only */
    /* R10 Task B: cooperative release is a default-off mechanism. The
     * scheduler must never probe or execute a coop TRIM unless the operator
     * (or the user-visible settings surface) explicitly enabled it. */
    int32_t coop_enabled;        /* default 0 — explicit opt-in only */
    const char *proc_root;       /* default "/proc" */
    const char *sys_root;        /* default "/sys" */
    const char *coop_socket_dir; /* NULL = $XDG_RUNTIME_DIR/memreduct-coop */
    /* R12: anonymous reclaim to ZRAM/swap. Default-off; only an explicit
     * caller enables it. The automatic rules whitelist never maps to it. */
    int32_t anon_enabled;        /* default 0 */
    int32_t anon_swappiness;     /* 1..200, default 200 */
    uint32_t anon_min_compression_ratio_centi; /* default 120 = 1.20:1 */
    uint64_t anon_refault_limit_bytes;         /* default 32 MiB */
    uint32_t anon_swap_io_limit_pages_per_s;   /* default 20000 */
    uint64_t anon_min_scope_bytes;             /* default 16 MiB */
    uint32_t anon_fraction_percent;            /* default 50% of resident anon */
    /* R13: preflight swap-backend risk. Defaults are stricter than R12:
     * disk swap already active above 2000 pages/s refuses before any write. */
    uint32_t anon_disk_swap_activity_limit_pages_per_s; /* default 2000 */
    uint32_t anon_preflight_window_ms;                  /* default 200 */
    uint32_t anon_medium_risk_budget_percent;           /* default 50 */
};

struct mr_sched_result {
    int64_t status;              /* 0 ok, 1 partial, 2 stopped, 3 refused */
    int64_t stop;                /* enum mr_sched_stop */
    int64_t mechanism;           /* what ran */
    char scope[128];
    int64_t requested_bytes;
    int64_t accepted_bytes;      /* kernel accepted bytes, NOT physical freed */
    int64_t app_returned_bytes;  /* cooperative: what the app itself reported */
    int64_t mem_available_before;
    int64_t mem_available_after; /* real post-op sample, -1 when not measured */
    uint32_t psi_before_centi;
    uint32_t psi_after_centi;    /* real post-op sample; see valid flag */
    uint8_t mem_available_after_valid;
    uint8_t psi_after_valid;
    /* honest accounting: requested is what we ASKED; accepted is what the
     * kernel counters say was admitted; neither is "freed" — the observed
     * machine delta is reported separately and may be dominated by unrelated
     * system activity. */
    int64_t anon_stop;           /* R12: enum mr_anon_stop of the anon run */
    /* R13: separate observations from the anon run. None of these is a
     * whole-machine net physical gain; backend is what was actually observed. */
    int anon_backend;            /* enum mr_anon_backend */
    int anon_backend_risk;       /* enum mr_anon_backend_risk */
    int anon_zram_only_observed;    /* 1 only with observed ZRAM + LOW risk */
    int64_t anon_scope_anon_drop_bytes;
    int64_t anon_mem_available_delta_bytes;
    int64_t anon_zram_used_delta_bytes;
    int64_t anon_disk_swap_used_delta_bytes;
    int64_t anon_scope_swap_current_delta_bytes;
};

struct mr_sched_anon_report {
    int64_t anon_stop;
    int backend_observed;
    int backend_risk;
    int zram_only_observed;
    int64_t scope_anon_drop_bytes;
    int64_t mem_available_delta_bytes;
    int64_t zram_used_delta_bytes;
    int64_t disk_swap_used_delta_bytes;
    int64_t scope_swap_current_delta_bytes;
};

/* Cross-round cooldown state. Each scope touched by a successful round is
 * stored with (uid, scope) -> cooldown_until_ms; the next round skips it
 * until that timestamp and reports MR_SCHED_STOP_COOLDOWN if nothing else is
 * eligible. Callers may supply their own state via mr_sched_round_with_state;
 * the plain mr_sched_round keeps a process-local default state so cooldown is
 * genuinely carried between rounds. */
#define MR_SCHED_STATE_MAX 64

struct mr_sched_state_entry {
    uint64_t user_uid;
    char scope[128];
    uint64_t cooldown_until_ms;
};

struct mr_sched_state {
    struct mr_sched_state_entry entries[MR_SCHED_STATE_MAX];
    int count;
};

/* Capability gates. Each is a plain function pointer so the production build
 * can ship default-off gates exactly like the existing balance bridges. */
typedef int (*mr_sched_gate_fn)(void);

/* Per-scope execution: writes to the scope's own memory.reclaim. Implemented
 * by delegating to balance_reclaim (R8 engine) — the scheduler never opens a
 * cgroup file itself for scope mechanisms. */
struct mr_sched_ops {
    /* estimate in bytes for the given scope (0 = this mechanism cannot act) */
    int64_t (*estimate)(const struct mr_sched_scope *scope,
                        const struct mr_sched_config *cfg);
    /* run: returns accepted bytes (>=0) or -errno; requested/accepted are
     * reported through the out pointers when non-NULL */
    int64_t (*execute)(const struct mr_sched_scope *scope,
                       const struct mr_sched_config *cfg,
                       int64_t request_bytes,
                       int64_t *out_accepted_bytes);
};

int64_t mr_sched_estimate_scope_file_first(const struct mr_sched_scope *s,
                                           const struct mr_sched_config *cfg);
int64_t mr_sched_estimate_scope_slab(const struct mr_sched_scope *s,
                                     const struct mr_sched_config *cfg);
int64_t mr_sched_estimate_scope_anon(const struct mr_sched_scope *s,
                                     const struct mr_sched_config *cfg);
int64_t mr_sched_execute_scope_file_first(const struct mr_sched_scope *s,
                                          const struct mr_sched_config *cfg,
                                          int64_t request_bytes,
                                          int64_t *out_accepted);
int64_t mr_sched_execute_scope_slab(const struct mr_sched_scope *s,
                                    const struct mr_sched_config *cfg,
                                    int64_t request_bytes,
                                    int64_t *out_accepted);
int64_t mr_sched_execute_scope_anon(const struct mr_sched_scope *s,
                                    const struct mr_sched_config *cfg,
                                    int64_t request_bytes,
                                    int64_t *out_accepted);
int64_t mr_sched_execute_scope_anon_ex(const struct mr_sched_scope *s,
                                       const struct mr_sched_config *cfg,
                                       int64_t request_bytes,
                                       int64_t *out_accepted,
                                       int64_t *out_anon_stop);
int64_t mr_sched_execute_scope_anon_ex2(const struct mr_sched_scope *s,
                                        const struct mr_sched_config *cfg,
                                        int64_t request_bytes,
                                        int64_t *out_accepted,
                                        struct mr_sched_anon_report *out_report);
int64_t mr_sched_execute_app_coop(const struct mr_sched_scope *s,
                                  const struct mr_sched_config *cfg,
                                  uint64_t expected_uid,
                                  int64_t request_bytes,
                                  int64_t *out_accepted);

/* Mechanism gates — mirrors of the existing production gates. */
int mr_sched_gate_scope_mechanisms(void);   /* always on: user's own cgroups */
int mr_sched_gate_app_coop(void);           /* on only with a verified endpoint */
int mr_sched_gate_global_pagecache(void);   /* mirrors mr_production_clean_enabled */
int mr_sched_gate_global_slab(void);        /* deliberately 0 until install
                                               wiring is owner-approved */

/* Read the scheduler's own slim view of one scope's memory.stat. Returns 0 on
 * success, -1 when unreadable (the scope is then skipped, never guessed).
 * The whole struct is initialised, including fields absent from memory.stat. */
int mr_sched_read_scope(const char *cgroup_dir, struct mr_sched_scope *out);

/* Enumerate the user's own app-scope leaf dirs under app.slice (leaf-only:
 * .slice parents are never returned, so attribution cannot double count).
 * Returns the number written to `out` (at most max). */
int mr_sched_scopes(const char *sys_root, uint64_t user_uid,
                    struct mr_sched_scope *out, int max);

void mr_sched_state_init(struct mr_sched_state *state);

/* One round with caller-owned cooldown state. */
void mr_sched_round_with_state(const struct mr_sched_config *cfg,
                               const struct mr_sched_evidence *ev,
                               struct mr_sched_state *state,
                               struct mr_sched_result *out);

/* One round using the process-local cooldown state (carried across calls). */
void mr_sched_round(const struct mr_sched_config *cfg,
                    const struct mr_sched_evidence *ev,
                    struct mr_sched_result *out);

/* User-readable reason (English when zh==0, Chinese when zh==1). */
const char *mr_sched_stop_text(int64_t stop, int zh);

/* defaults */
void mr_sched_config_default(struct mr_sched_config *cfg);

#ifdef __cplusplus
}
#endif
#endif /* MEMREDUCT_SCHEDULER_H */
