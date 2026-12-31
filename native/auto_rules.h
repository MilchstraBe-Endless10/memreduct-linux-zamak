/* SPDX-License-Identifier: GPL-3.0-or-later */
/* R10-D: automatic cleanup RULE ENGINE (decision only, never executes).

   Task D "自动清理规则编辑器" decision core. This module decides WHETHER an
   automatic round may run and WHICH whitelisted mechanisms it may use; it
   never reclaims anything itself. Execution stays in scheduler.c, which keeps
   its own gates, budgets and honest accounting.

   Product constraints this file enforces (R8-R8-PRODUCT-DECISION.md §101:
   "触发前置 + PSI 守卫 + 滞回（默认不启用定时）"; AGENTS.md §2: automatic
   mode must be off by default and must never silently activate):

   - default OFF: every field starts disabled; the whitelist starts with only
     the file-first scope mechanism, which is the only verified safe path;
   - hysteresis: once triggered the engine stays "active" until available
     memory recovers past threshold + hysteresis, so a machine hovering at the
     threshold cannot flip-flop into round after round;
   - cooldown: after a trigger, the next pressure trigger waits
     cooldown minutes (recovery is separate from this timer);
   - PSI guard: machine some-stall above the absolute ceiling refuses the
     round regardless of pressure (never make a stalled machine worse);
   - timer path: only when explicitly enabled, and the interval gate is
     separate from the pressure threshold;
   - whitelist: the decision only proposes mechanisms present in the mask;
     slab / global pagecache / cooperative start absent from the default mask
     because each lost its default claim on evidence (R9/R9.1 reports).

   The engine is a pure function: every input is passed in, nothing is read
   from files, clocks or the environment. That keeps it testable under
   ASan/UBSan and lets the GUI layer (or any future wiring) drive it with
   editor values without touching storage. Values arriving from the editor
   pass through mr_auto_rules_clamp, mirroring how preferences_store falls
   back to safe defaults for out-of-range extensions instead of refusing the
   whole file. */
#ifndef MR_AUTO_RULES_H
#define MR_AUTO_RULES_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Mechanism whitelist bits. Order mirrors scheduler.c's registered
   mechanisms; PAGEOUT is deliberately absent (never registered, R9). */
#define MR_AUTO_MECH_SCOPE_FILE     (1u << 0) /* file-first scope reclaim */
#define MR_AUTO_MECH_COOP_APP       (1u << 1) /* cooperative app TRIM */
#define MR_AUTO_MECH_GLOBAL_PAGECACHE (1u << 2) /* global page cache */
#define MR_AUTO_MECH_GLOBAL_SLAB    (1u << 3) /* global slab (opt-in only) */

enum mr_auto_decision {
    MR_AUTO_DECISION_IDLE = 0,          /* no trigger; may include recovery */
    MR_AUTO_DECISION_TRIGGER = 1,       /* run a round now (mask lists what) */
    MR_AUTO_DECISION_WAIT_HYSTERESIS = 2, /* active; waiting for recovery */
    MR_AUTO_DECISION_WAIT_COOLDOWN = 3,
    MR_AUTO_DECISION_REFUSED_PSI = 4,
    MR_AUTO_DECISION_DISABLED = 5,
    MR_AUTO_DECISION_NO_MECHANISM = 6,  /* enabled but whitelist empty */
    MR_AUTO_DECISION_WAIT_TIMER = 7     /* timer path not due yet */
};

/* Ranges mirror preferences_store.h (schema 2: threshold 75..98 default 90,
   cooldown 5..1440 default 30) plus the rule-only fields. */
#define MR_AUTO_THRESHOLD_MIN    75
#define MR_AUTO_THRESHOLD_MAX    98
#define MR_AUTO_THRESHOLD_DEFAULT 90
#define MR_AUTO_HYSTERESIS_MIN   5
#define MR_AUTO_HYSTERESIS_MAX   20
#define MR_AUTO_HYSTERESIS_DEFAULT 10
#define MR_AUTO_COOLDOWN_MIN      5
#define MR_AUTO_COOLDOWN_MAX   1440
#define MR_AUTO_COOLDOWN_DEFAULT 30
#define MR_AUTO_INTERVAL_MIN      5
#define MR_AUTO_INTERVAL_MAX   1440
#define MR_AUTO_INTERVAL_DEFAULT 30
/* PSI some-stall absolute ceiling, in centi-percent (4000 = 40.00%). */
#define MR_AUTO_PSI_GUARD_DEFAULT 4000u
#define MR_AUTO_PSI_GUARD_MAX    10000u

/* One rule set as the editor would leave it. All fields are explicit; there
 * is no hidden global state. */
struct mr_auto_rules {
    int32_t enabled;              /* 0/1 — DEFAULT 0 (hard product rule) */
    int32_t threshold_percent;    /* trigger below this, 75..98 */
    int32_t hysteresis_percent;   /* recover at threshold + this, 5..20 */
    int32_t cooldown_min;         /* minutes between pressure triggers */
    int32_t interval_enable;      /* 0/1 — DEFAULT 0 (hard product rule) */
    int32_t interval_min;         /* timer period, 5..1440 */
    uint32_t psi_guard_centi;     /* absolute PSI some ceiling */
    uint32_t mechanism_mask;      /* MR_AUTO_MECH_* bits, default scope-file */
};

/* Cross-round state owned by the caller (one per running engine). */
struct mr_auto_state {
    int32_t phase;                /* 0 idle, 1 active (post-trigger) */
    uint64_t last_trigger_ms;     /* 0 = never triggered */
};

/* One round's machine evidence, measured by the caller. */
struct mr_auto_input {
    uint64_t now_ms;
    uint32_t mem_used_centi;      /* memory used percent, 0..10000; clamped */
    uint32_t psi_some_centi;      /* machine some-stall; clamped */
    int32_t trigger_source;       /* 0 = pressure, 1 = timer tick */
};

struct mr_auto_decision_out {
    int32_t decision;             /* enum mr_auto_decision */
    uint32_t mechanism_mask;      /* proposed mechanisms when TRIGGER */
    int32_t recovered;            /* 1 when this round ended an active phase */
};

void mr_auto_rules_default(struct mr_auto_rules *rules);
void mr_auto_state_init(struct mr_auto_state *state);

/* Clamp editor-facing values into the legal ranges above; also normalizes
 * enabled/interval_enable to strict 0/1 and drops unknown mechanism bits.
 * Never refuses: an out-of-range field falls back to its default, matching
 * the preferences_store extension policy. */
void mr_auto_rules_clamp(struct mr_auto_rules *rules);

/* Assemble rules from raw editor/preference values (typically the existing
 * mr_preferences_get_auto_* getters). Timer enable, hysteresis, PSI guard
 * and the mechanism whitelist are rule-only: callers pass their runtime
 * values here; the safe defaults below come from mr_auto_rules_default. */
void mr_auto_rules_from_values(int32_t enabled, int32_t threshold_percent,
                               int32_t cooldown_min,
                               struct mr_auto_rules *rules);

/* Pure decision. Reads rules+state+input, writes out and mutates state only
 * on TRIGGER (last_trigger_ms=now, phase=1) or on recovery (phase=0). Every
 * other outcome leaves state untouched. */
void mr_auto_rules_decide(const struct mr_auto_rules *rules,
                          struct mr_auto_state *state,
                          const struct mr_auto_input *input,
                          struct mr_auto_decision_out *out);

/* User-facing reason text, zh (zh=1) or English (zh=0). Never NULL. */
const char *mr_auto_decision_text(int32_t decision, int zh);

/* ---- whitelist -> scheduler mechanism mapping (R10-D) -------------------
 * The decision engine speaks editor whitelist bits; the scheduler speaks
 * its own mechanism enum and keeps its own registered candidate table.
 * These functions are the ONLY place the two vocabularies meet; the table
 * must mirror the candidate list inside mr_sched_round (native/scheduler.c):
 * scope file-first is the always-on registered candidate, cooperative trim
 * is the fallback probe behind its own verified-endpoint gate, and the two
 * global drop_caches paths are deliberately NOT registered with the
 * scheduler, so no whitelist combination can reach them from automatic
 * mode. */

/* Map one editor whitelist bit to the scheduler mechanism id that actually
 * executes it, or -1 when the scheduler has no registered execution path
 * for that bit. Current table:
 *   MR_AUTO_MECH_SCOPE_FILE       -> MR_SCHED_SCOPE_FILE_FIRST
 *   MR_AUTO_MECH_COOP_APP         -> MR_SCHED_APP_COOP (runtime-gated: only
 *                                    runs with a verified opted-in endpoint,
 *                                    see mr_sched_gate_app_coop)
 *   MR_AUTO_MECH_GLOBAL_PAGECACHE -> -1 (no scheduler candidate registered)
 *   MR_AUTO_MECH_GLOBAL_SLAB      -> -1 (no scheduler candidate registered)
 * Unknown bits map to -1. Pure table lookup: no I/O, no clock. */
int mr_auto_mech_to_sched(uint32_t mechanism_bit);

/* Production runtime gate: route a scheduler mechanism id to the real
 * mr_sched_gate_* mirrors (scope mechanisms always on; cooperative trim
 * only with a verified opted-in endpoint; global paths never — they have
 * no scheduler candidate anyway). Callers pass this to
 * mr_auto_executable_mechanisms; linking it pulls the scheduler gate
 * symbols, so pure-engine tests that never call it stay dependency-free. */
int mr_auto_sched_gate_default(int sched_mech_id);

/* Intersect the editor whitelist with the scheduler's runnable mechanisms.
 * Returns a bitmask of scheduler mechanism ids (bit (1 << id)); an empty
 * result means an automatic round must not run at all even though the
 * engine may report TRIGGER against the raw whitelist. gate_fn receives
 * the scheduler mechanism id and returns non-zero when that mechanism may
 * run right now (production passes mr_auto_sched_gate_default); NULL skips
 * the runtime gate and keeps every statically-mapped bit. Pure: no I/O,
 * no environment reads. */
uint32_t mr_auto_executable_mechanisms(const struct mr_auto_rules *rules,
                                       int (*gate_fn)(int sched_mech_id));

#ifdef __cplusplus
}
#endif
#endif /* MR_AUTO_RULES_H */
