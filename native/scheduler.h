/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 unified smart-reclaim scheduler (Agent C).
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
 *  - low yield stops the round; worsening pressure stops the round;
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
                                      opted-in socket (R9 Agent B) */
    MR_SCHED_GLOBAL_PAGECACHE = 4, /* M0 privileged helper, drop_caches=1 */
    MR_SCHED_GLOBAL_SLAB = 5       /* privileged drop_caches=2 backend: code
                                      and tests exist; the policy file and
                                      install wiring stay unshipped until the
                                      Owner separately approves real global
                                      slab reclaim */
};

/* Why the round refused to start or stopped mid-way. */
enum mr_sched_stop {
    MR_SCHED_STOP_NONE = 0,
    MR_SCHED_STOP_NO_MECHANISM = 1,   /* every gate answered 0 */
    MR_SCHED_STOP_NO_CANDIDATE = 2,   /* estimates all zero */
    MR_SCHED_STOP_BUDGET = 3,         /* round budget spent */
    MR_SCHED_STOP_LOW_YIELD = 4,      /* observed gain below the floor */
    MR_SCHED_STOP_PRESSURE_WORSE = 5,
    MR_SCHED_STOP_COOLDOWN = 6,
    MR_SCHED_STOP_APP_UNSUPPORTED = 7 /* no opted-in cooperative app */
};

/* One candidate scope, read by the scheduler's own slim reader. */
struct mr_sched_scope {
    char name[128];
    int64_t file_bytes;
    int64_t active_file;
    int64_t inactive_file;
    int64_t slab_reclaimable;
    int64_t anon_bytes;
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
    uint32_t psi_rise_stop_centi;/* stop if psi grew by this much mid-round */
    uint32_t min_yield_percent;  /* accepted/requested floor (0 = off) */
    uint32_t slab_fraction_percent; /* how much slab_reclaimable counts (50) */
    uint64_t cooldown_ms;
    int32_t slab_enabled;        /* R9.1 Task A: default 0 — the scope-slab
                                    write could not be attributed to real
                                    reclaim on this kernel (EAGAIN + kernel
                                    self-reclaim), so it lost its default
                                    candidate claim; opt-in only */
    const char *proc_root;       /* default "/proc" */
    const char *sys_root;        /* default "/sys" */
    const char *coop_socket_dir; /* NULL = $XDG_RUNTIME_DIR/memreduct-coop */
};

struct mr_sched_result {
    int64_t status;              /* 0 ok, 1 partial, 2 stopped, 3 refused */
    int64_t stop;                /* enum mr_sched_stop */
    int64_t mechanism;           /* what ran */
    char scope[128];
    int64_t requested_bytes;
    int64_t accepted_bytes;
    int64_t app_returned_bytes;  /* cooperative: what the app itself reported */
    int64_t mem_available_before;
    int64_t mem_available_after;
    uint32_t psi_before_centi;
    uint32_t psi_after_centi;
    /* honest accounting: requested is what we ASKED; accepted is what the
     * kernel counters say was admitted; neither is "freed" — the observed
     * machine delta is reported separately and may be dominated by unrelated
     * system activity. */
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
int64_t mr_sched_execute_scope_file_first(const struct mr_sched_scope *s,
                                          const struct mr_sched_config *cfg,
                                          int64_t request_bytes,
                                          int64_t *out_accepted);
int64_t mr_sched_execute_scope_slab(const struct mr_sched_scope *s,
                                    const struct mr_sched_config *cfg,
                                    int64_t request_bytes,
                                    int64_t *out_accepted);
int64_t mr_sched_execute_app_coop(const struct mr_sched_scope *s,
                                  const struct mr_sched_config *cfg,
                                  int64_t request_bytes,
                                  int64_t *out_accepted);

/* Mechanism gates — mirrors of the existing production gates. */
int mr_sched_gate_scope_mechanisms(void);   /* always on: user's own cgroups */
int mr_sched_gate_app_coop(void);           /* on only if the socket dir has entries */
int mr_sched_gate_global_pagecache(void);   /* mirrors mr_production_clean_enabled */
int mr_sched_gate_global_slab(void);        /* new: default off until install
                                               wiring is owner-approved */

/* Read the scheduler's own slim view of one scope's memory.stat. Returns 0 on
 * success, -1 when unreadable (the scope is then skipped, never guessed). */
int mr_sched_read_scope(const char *cgroup_dir, struct mr_sched_scope *out);

/* Enumerate the user's own app-scope leaf dirs under app.slice (leaf-only:
 * parents are never returned, so attribution cannot double count). Returns
 * the number written to `out` (at most max). */
int mr_sched_scopes(const char *sys_root, uint64_t user_uid,
                    struct mr_sched_scope *out, int max);

/* One round. Picks the mechanism with the largest safe estimate, runs it
 * within budget, monitors yield and pressure, and stops honestly. */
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
