/* SPDX-License-Identifier: GPL-3.0-or-later */
/* R10-F integration: see auto_exec_gui.h for the contract. */
#include "auto_exec_gui.h"
#include "auto_rules.h"
#include "scheduler.h"

#include <stddef.h>
#include <unistd.h> /* getuid */

static struct mr_auto_state gui_state;
static int gui_state_ready;

static int64_t last_decision = -1;
static int64_t last_exec_bits = -1;
static int64_t last_status = -1;
static int64_t last_stop = -1;
static int64_t last_mechanism = -1;
static int64_t last_accepted = -1;

int64_t mr_auto_gui_round(int32_t enabled, int32_t threshold_percent,
                          int32_t cooldown_min, int32_t hysteresis_percent,
                          int32_t interval_enable, int32_t interval_min,
                          int64_t psi_guard_centi, int64_t mechanism_mask,
                          int32_t mem_used_centi, int32_t psi_some_centi,
                          int32_t trigger_source, int64_t now_ms,
                          int64_t mem_available_bytes) {
    if (!gui_state_ready) {
        mr_auto_state_init(&gui_state);
        gui_state_ready = 1;
    }

    struct mr_auto_rules rules;
    mr_auto_rules_from_values(enabled, threshold_percent, cooldown_min, &rules);
    rules.hysteresis_percent = hysteresis_percent;
    rules.interval_enable = interval_enable;
    rules.interval_min = interval_min;
    rules.psi_guard_centi = (uint32_t)psi_guard_centi;
    rules.mechanism_mask = (uint32_t)mechanism_mask;
    mr_auto_rules_clamp(&rules);

    struct mr_auto_input input;
    input.now_ms = (uint64_t)now_ms;
    input.mem_used_centi = (uint32_t)mem_used_centi;
    input.psi_some_centi = (uint32_t)psi_some_centi;
    input.trigger_source = trigger_source;

    struct mr_auto_decision_out out;
    mr_auto_rules_decide(&rules, &gui_state, &input, &out);
    last_decision = out.decision;
    if (out.decision != MR_AUTO_DECISION_TRIGGER) return out.decision;

    const uint32_t exec = mr_auto_executable_mechanisms(
        &rules, mr_auto_sched_gate_default);
    last_exec_bits = (int64_t)exec;
    if (exec == 0) return MR_AUTO_DECISION_NO_MECHANISM;

    struct mr_sched_config cfg;
    mr_sched_config_default(&cfg);
    cfg.psi_stop_centi = rules.psi_guard_centi;

    struct mr_sched_evidence ev;
    ev.now_ms = (uint64_t)now_ms;
    ev.mem_available = (uint64_t)mem_available_bytes;
    ev.psi_some_centi = (uint32_t)psi_some_centi;
    ev.pswpin = 0; /* not measured by the GUI; scheduler.c does not consume it */
    ev.user_uid = (uint64_t)getuid();

    struct mr_sched_result res;
    mr_sched_round(&cfg, &ev, &res);
    last_status = res.status;
    last_stop = res.stop;
    last_mechanism = res.mechanism;
    last_accepted = res.accepted_bytes;
    return 100 + res.status;
}

int64_t mr_auto_gui_decide(int32_t enabled, int32_t threshold_percent,
                           int32_t cooldown_min, int32_t hysteresis_percent,
                           int32_t interval_enable, int32_t interval_min,
                           int64_t psi_guard_centi, int64_t mechanism_mask,
                           int32_t mem_used_centi, int32_t psi_some_centi,
                           int32_t trigger_source, int64_t now_ms,
                           int64_t mem_available_bytes) {
    (void)mem_available_bytes;
    if (!gui_state_ready) {
        mr_auto_state_init(&gui_state);
        gui_state_ready = 1;
    }
    struct mr_auto_rules rules;
    mr_auto_rules_from_values(enabled, threshold_percent, cooldown_min, &rules);
    rules.hysteresis_percent = hysteresis_percent;
    rules.interval_enable = interval_enable;
    rules.interval_min = interval_min;
    rules.psi_guard_centi = (uint32_t)psi_guard_centi;
    rules.mechanism_mask = (uint32_t)mechanism_mask;
    mr_auto_rules_clamp(&rules);
    struct mr_auto_input input;
    input.now_ms = (uint64_t)now_ms;
    input.mem_used_centi = (uint32_t)mem_used_centi;
    input.psi_some_centi = (uint32_t)psi_some_centi;
    input.trigger_source = trigger_source;
    struct mr_auto_decision_out out;
    mr_auto_rules_decide(&rules, &gui_state, &input, &out);
    last_decision = out.decision;
    if (out.decision == MR_AUTO_DECISION_TRIGGER) {
        last_exec_bits = (int64_t)mr_auto_executable_mechanisms(
            &rules, mr_auto_sched_gate_default);
    } else {
        last_exec_bits = 0;
    }
    return out.decision;
}

int64_t mr_auto_gui_last_decision(void) { return last_decision; }
int64_t mr_auto_gui_last_exec_bits(void) { return last_exec_bits; }
int64_t mr_auto_gui_last_status(void) { return last_status; }
int64_t mr_auto_gui_last_stop(void) { return last_stop; }
int64_t mr_auto_gui_last_mechanism(void) { return last_mechanism; }
int64_t mr_auto_gui_last_accepted(void) { return last_accepted; }

void mr_auto_gui_reset_state(void) {
    mr_auto_state_init(&gui_state);
    gui_state_ready = 1;
    last_decision = -1;
    last_exec_bits = -1;
    last_status = -1;
    last_stop = -1;
    last_mechanism = -1;
    last_accepted = -1;
}
