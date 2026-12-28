/* SPDX-License-Identifier: GPL-3.0-or-later */
/* R10-D: see auto_rules.h. Pure decision engine — no I/O, no clocks, no
   environment reads; every input arrives through the structs. */
#include "auto_rules.h"

#define MS_PER_MIN 60000ULL
#define KNOWN_MECH_MASK (MR_AUTO_MECH_SCOPE_FILE | MR_AUTO_MECH_COOP_APP | \
                         MR_AUTO_MECH_GLOBAL_PAGECACHE | MR_AUTO_MECH_GLOBAL_SLAB)
#define CENTI_MAX 10000u

static int32_t clamp_or_default(int32_t value, int32_t min, int32_t max,
                                int32_t fallback) {
    if (value < min || value > max) return fallback;
    return value;
}

static uint32_t clamp_centi(uint32_t value) {
    return value > CENTI_MAX ? CENTI_MAX : value;
}

void mr_auto_rules_default(struct mr_auto_rules *rules) {
    rules->enabled = 0;                    /* hard product rule: default off */
    rules->threshold_percent = MR_AUTO_THRESHOLD_DEFAULT;
    rules->hysteresis_percent = MR_AUTO_HYSTERESIS_DEFAULT;
    rules->cooldown_min = MR_AUTO_COOLDOWN_DEFAULT;
    rules->interval_enable = 0;            /* hard product rule: timer off */
    rules->interval_min = MR_AUTO_INTERVAL_DEFAULT;
    rules->psi_guard_centi = MR_AUTO_PSI_GUARD_DEFAULT;
    rules->mechanism_mask = MR_AUTO_MECH_SCOPE_FILE;
}

void mr_auto_state_init(struct mr_auto_state *state) {
    state->phase = 0;
    state->last_trigger_ms = 0;
}

void mr_auto_rules_clamp(struct mr_auto_rules *rules) {
    rules->enabled = rules->enabled ? 1 : 0;
    rules->interval_enable = rules->interval_enable ? 1 : 0;
    rules->threshold_percent = clamp_or_default(rules->threshold_percent,
        MR_AUTO_THRESHOLD_MIN, MR_AUTO_THRESHOLD_MAX, MR_AUTO_THRESHOLD_DEFAULT);
    rules->hysteresis_percent = clamp_or_default(rules->hysteresis_percent,
        MR_AUTO_HYSTERESIS_MIN, MR_AUTO_HYSTERESIS_MAX, MR_AUTO_HYSTERESIS_DEFAULT);
    rules->cooldown_min = clamp_or_default(rules->cooldown_min,
        MR_AUTO_COOLDOWN_MIN, MR_AUTO_COOLDOWN_MAX, MR_AUTO_COOLDOWN_DEFAULT);
    rules->interval_min = clamp_or_default(rules->interval_min,
        MR_AUTO_INTERVAL_MIN, MR_AUTO_INTERVAL_MAX, MR_AUTO_INTERVAL_DEFAULT);
    if (rules->psi_guard_centi > MR_AUTO_PSI_GUARD_MAX)
        rules->psi_guard_centi = MR_AUTO_PSI_GUARD_DEFAULT;
    rules->mechanism_mask = rules->mechanism_mask & KNOWN_MECH_MASK;
}

void mr_auto_rules_from_values(int32_t enabled, int32_t threshold_percent,
                               int32_t cooldown_min,
                               struct mr_auto_rules *rules) {
    mr_auto_rules_default(rules);
    rules->enabled = enabled ? 1 : 0;
    rules->threshold_percent = threshold_percent;
    rules->cooldown_min = cooldown_min;
    mr_auto_rules_clamp(rules);
}

void mr_auto_rules_decide(const struct mr_auto_rules *rules,
                          struct mr_auto_state *state,
                          const struct mr_auto_input *input,
                          struct mr_auto_decision_out *out) {
    out->recovered = 0;
    out->mechanism_mask = 0;

    if (!rules->enabled) {
        out->decision = MR_AUTO_DECISION_DISABLED;
        return;
    }
    if (rules->mechanism_mask == 0) {
        out->decision = MR_AUTO_DECISION_NO_MECHANISM;
        return;
    }
    if (clamp_centi(input->psi_some_centi) > rules->psi_guard_centi) {
        out->decision = MR_AUTO_DECISION_REFUSED_PSI;
        return;
    }

    const uint32_t mem = clamp_centi(input->mem_used_centi);
    const int32_t threshold_centi = rules->threshold_percent * 100;
    const int32_t recover_centi =
        (rules->threshold_percent - rules->hysteresis_percent) * 100;

    /* Active pressure episode: stay quiet until used memory falls back
     * below threshold - hysteresis. This is the flip-flop guard. */
    if (state->phase == 1) {
        if (mem <= (uint32_t)recover_centi) {
            state->phase = 0;
            out->recovered = 1;
            out->decision = MR_AUTO_DECISION_IDLE;
            return;
        }
        out->decision = MR_AUTO_DECISION_WAIT_HYSTERESIS;
        return;
    }

    if (input->trigger_source == 1) {
        /* Timer path: only when explicitly enabled, due once per interval. */
        if (!rules->interval_enable) {
            out->decision = MR_AUTO_DECISION_IDLE;
            return;
        }
        const uint64_t interval_ms = (uint64_t)rules->interval_min * MS_PER_MIN;
        if (state->last_trigger_ms != 0 &&
            input->now_ms - state->last_trigger_ms < interval_ms) {
            out->decision = MR_AUTO_DECISION_WAIT_TIMER;
            return;
        }
        state->last_trigger_ms = input->now_ms;
        out->mechanism_mask = rules->mechanism_mask;
        out->decision = MR_AUTO_DECISION_TRIGGER;
        return;
    }

    /* Pressure path: trigger when used memory reaches the threshold,
     * quiet during cooldown. */
    if (mem < (uint32_t)threshold_centi) {
        out->decision = MR_AUTO_DECISION_IDLE;
        return;
    }
    const uint64_t cooldown_ms = (uint64_t)rules->cooldown_min * MS_PER_MIN;
    if (state->last_trigger_ms != 0 &&
        input->now_ms - state->last_trigger_ms < cooldown_ms) {
        out->decision = MR_AUTO_DECISION_WAIT_COOLDOWN;
        return;
    }
    state->last_trigger_ms = input->now_ms;
    state->phase = 1;
    out->mechanism_mask = rules->mechanism_mask;
    out->decision = MR_AUTO_DECISION_TRIGGER;
}

const char *mr_auto_decision_text(int32_t decision, int zh) {
    switch (decision) {
    case MR_AUTO_DECISION_IDLE:
        return zh ? "空闲：未满足触发条件" : "idle: trigger conditions not met";
    case MR_AUTO_DECISION_TRIGGER:
        return zh ? "触发：按白名单执行一轮回收" : "trigger: run one round via whitelist";
    case MR_AUTO_DECISION_WAIT_HYSTERESIS:
        return zh ? "滞回等待：已触发过，等内存恢复" : "hysteresis: triggered, waiting for recovery";
    case MR_AUTO_DECISION_WAIT_COOLDOWN:
        return zh ? "冷却等待：距上次触发不足冷却时间" : "cooldown: last trigger too recent";
    case MR_AUTO_DECISION_REFUSED_PSI:
        return zh ? "PSI 守卫：系统压力过高，拒绝本轮" : "PSI guard: system too busy, round refused";
    case MR_AUTO_DECISION_DISABLED:
        return zh ? "自动清理已关闭" : "automatic cleanup is off";
    case MR_AUTO_DECISION_NO_MECHANISM:
        return zh ? "白名单为空：无可用机制" : "empty whitelist: no mechanism allowed";
    case MR_AUTO_DECISION_WAIT_TIMER:
        return zh ? "定时等待：未到下一次定时间隔" : "timer: next interval not due";
    default:
        return zh ? "未知决策" : "unknown decision";
    }
}
