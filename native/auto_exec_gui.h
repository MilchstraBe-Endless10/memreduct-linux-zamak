/* SPDX-License-Identifier: GPL-3.0-or-later */
/* R10-F integration: flat-FFI bridge for the Zam GUI's auto-mode tick.
 *
 * The GUI (src/main.zm) speaks primitives only; the rule engine (auto_rules)
 * and the scheduler (scheduler.c) speak structs. This bridge is the ONLY
 * place the two meet for the GUI path. It owns no policy of its own beyond
 * "TRIGGER with an empty executable set cannot run a scheduler round":
 * - rules assembly: mr_auto_rules_from_values + rule-only fields + clamp
 *   (clamp never refuses; defaults come from mr_auto_rules_default values).
 * - cross-round mr_auto_state is process-local statics, mirroring
 *   mr_sched_round's own process-local cooldown-state pattern.
 * - decision consumption: TRIGGER -> mr_auto_executable_mechanisms with the
 *   production gate (mr_auto_sched_gate_default). An empty executable set
 *   (e.g. whitelist holds only the two global bits, which map to -1) returns
 *   MR_AUTO_DECISION_NO_MECHANISM: the caller falls back to the F-05
 *   self-reclaim path. No global drop_caches path is reachable here.
 * - round config: mr_sched_config_default with psi_stop_centi overridden by
 *   the user's PSI guard; the scheduler's own candidate table and gates stay
 *   authoritative (cooldown, budget, app-coop opt-in live there).
 */
#ifndef MR_AUTO_EXEC_GUI_H
#define MR_AUTO_EXEC_GUI_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* One GUI tick round. trigger_source: 0 = pressure path, 1 = timer path
 * (only triggers when interval_enable is on). Returns:
 *   0..7   — the mr_auto_decision value when no round ran
 *  100..103— 100 + mr_sched_result.status when a round ran
 */
int64_t mr_auto_gui_round(int32_t enabled, int32_t threshold_percent,
                          int32_t cooldown_min, int32_t hysteresis_percent,
                          int32_t interval_enable, int32_t interval_min,
                          int64_t psi_guard_centi, int64_t mechanism_mask,
                          int32_t mem_used_centi, int32_t psi_some_centi,
                          int32_t trigger_source, int64_t now_ms,
                          int64_t mem_available_bytes);

/* R18 decision-only entry point: same rules and state as round(), but never
 * executes a scheduler round.  The GUI uses this to start the unified
 * product_clean auto round asynchronously. */
int64_t mr_auto_gui_decide(int32_t enabled, int32_t threshold_percent,
                           int32_t cooldown_min, int32_t hysteresis_percent,
                           int32_t interval_enable, int32_t interval_min,
                           int64_t psi_guard_centi, int64_t mechanism_mask,
                           int32_t mem_used_centi, int32_t psi_some_centi,
                           int32_t trigger_source, int64_t now_ms,
                           int64_t mem_available_bytes);

/* Last-round facts (process-local, -1 before the first round). */
int64_t mr_auto_gui_last_decision(void);
int64_t mr_auto_gui_last_exec_bits(void);
int64_t mr_auto_gui_last_status(void);
int64_t mr_auto_gui_last_stop(void);
int64_t mr_auto_gui_last_mechanism(void);
int64_t mr_auto_gui_last_accepted(void);

/* Test hook: reset the process-local cross-round state. */
void mr_auto_gui_reset_state(void);

#ifdef __cplusplus
}
#endif
#endif /* MR_AUTO_EXEC_GUI_H */
