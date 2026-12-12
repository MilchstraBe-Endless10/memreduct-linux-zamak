#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
#
# input-integrity-lib.sh — shared engine for the input-integrity lanes.
#
# Reconciles synthetic key sends against application-side CI markers
# (CI_KEY / CI_SETTINGS_KEY_EVENT, emitted by native/gui_test.c when
# MEMREDUCT_CI=1). A key counts as lost only after the capped
# verify-and-resend cycle: this is transport-layer retransmission with an
# explicit upper bound, not a way to paper over delivery failure — the
# resend count is reported in every JSON artifact.
#
# Lane scripts source this file and must provide BEFORE calling
# run_integrity_round:
#   marker_log           path of the app's marker (stderr) log
#   KEY_MIX              array of safe key names
#   INJECT_INTERVAL      seconds between sends
#   MARKER_WAIT_ITERATIONS  polls of 0.1s to wait for one marker
#   RESEND_CAP           extra attempts per key (fixed at 1)
#   hook_send_key KEY    transport (wtype / xdotool / self-test stub)
# Plus the report variables consumed by write_json_report:
#   BACKEND_LABEL, SKIPPED_ROUNDS, YDOTOOL_PROBE_JSON
#
# Engine state after the run: TOTAL_SENT, TOTAL_RESENT, TOTAL_LOST,
# and per last round: ROUND_SENT / ROUND_ARRIVED / ROUND_LOST.
# Lanes must initialise ROUNDS_JSON_LINES=() before the first round.

marker_pattern() { printf '^(CI_KEY|CI_SETTINGS_KEY_EVENT) name=%s$' "$1"; }

marker_count() {
    local log="$1" key="$2"
    grep -cE "$(marker_pattern "$key")" "$log" 2>/dev/null || true
}

poll_marker() {
    # poll_marker <log> <key> <baseline_count> <iterations_of_0.1s>
    local log="$1" key="$2" base="$3" iterations="$4"
    local i target=$((base + 1))
    for ((i = 0; i < iterations; i++)); do
        [[ "$(marker_count "$log" "$key")" -ge "$target" ]] && return 0
        sleep 0.1
    done
    [[ "$(marker_count "$log" "$key")" -ge "$target" ]]
}

hook_poll_marker() {
    # hook_poll_marker <key> <baseline>
    if [[ "${INDIT_SELFTEST:-0}" == "1" ]]; then
        hook_selftest_poll_marker "$@"
        return
    fi
    poll_marker "$marker_log" "$1" "$2" "$MARKER_WAIT_ITERATIONS"
}

run_integrity_round() {
    # run_integrity_round <round_number>
    local round="$1" i key base verdict attempt
    ROUND_SENT=()
    ROUND_ARRIVED=()
    ROUND_LOST=()
    for ((i = 0; i < KEYS_PER_ROUND; i++)); do
        key="${KEY_MIX[$((i % ${#KEY_MIX[@]}))]}"
        base="$(marker_count "$marker_log" "$key")"
        ROUND_SENT+=("$key")
        verdict="lost"
        for ((attempt = 1; attempt <= RESEND_CAP + 1; attempt++)); do
            sleep "$INJECT_INTERVAL"
            hook_send_key "$key"
            if hook_poll_marker "$key" "$base"; then
                if [[ "$attempt" == 1 ]]; then
                    verdict="arrived"
                else
                    verdict="arrived_after_resend"
                fi
                break
            fi
            [[ "$attempt" -le "$RESEND_CAP" ]] || break
        done
        case "$verdict" in
            arrived) ROUND_ARRIVED+=("$key") ;;
            arrived_after_resend) ROUND_ARRIVED+=("$key"); TOTAL_RESENT=$((TOTAL_RESENT + 1)) ;;
            lost) ROUND_LOST+=("$key"); TOTAL_LOST=$((TOTAL_LOST + 1)) ;;
        esac
        TOTAL_SENT=$((TOTAL_SENT + 1))
    done
    # Per-round evidence for the JSON report ("arrived" includes resends
    # that recovered the key; "lost" is final misses only).
    local lost_json="" j
    for ((j = 0; j < ${#ROUND_LOST[@]}; j++)); do
        [[ $j -gt 0 ]] && lost_json+=", "
        lost_json+="\"${ROUND_LOST[$j]}\""
    done
    ROUNDS_JSON_LINES+=("{\"round\": $round, \"sent\": ${#ROUND_SENT[@]}, \"arrived\": ${#ROUND_ARRIVED[@]}, \"lost\": ${#ROUND_LOST[@]}, \"lost_keys\": [$lost_json]}")
}

loss_rate() {
    awk -v l="$TOTAL_LOST" -v s="$TOTAL_SENT" 'BEGIN { printf "%.4f", (s > 0) ? l / s : 0 }'
}

write_json_report() {
    local out="$1" i key
    {
        printf '{\n'
        printf '  "tool": "input-integrity",\n'
        printf '  "backend": "%s",\n' "$BACKEND_LABEL"
        printf '  "generated_utc": "%s",\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        printf '  "config": {"rounds": %s, "keys_per_round": %s, "inject_interval": %s, "round_gap_seconds": %s, "marker_wait_iterations": %s, "resend_cap": %s},\n' \
            "$ROUNDS" "$KEYS_PER_ROUND" "$INJECT_INTERVAL" "$ROUND_GAP_SECONDS" "$MARKER_WAIT_ITERATIONS" "$RESEND_CAP"
        printf '  "totals": {"sent": %s, "arrived_first_try": %s, "arrived_after_resend": %s, "lost": %s, "resends_used": %s, "loss_rate": %s},\n' \
            "$TOTAL_SENT" "$((TOTAL_SENT - TOTAL_LOST - TOTAL_RESENT))" "$TOTAL_RESENT" "$TOTAL_LOST" "$TOTAL_RESENT" "$(loss_rate)"
        printf '  "per_key": {'
        for ((i = 0; i < ${#KEY_MIX[@]}; i++)); do
            key="${KEY_MIX[$i]}"
            printf '"%s": {"markers_seen": %s}%s' "$key" "$(marker_count "$marker_log" "$key")" "$([[ $i -lt $((${#KEY_MIX[@]} - 1)) ]] && printf ,)"
        done
        printf '},\n'
        printf '  "rounds": [%s],\n' "$(IFS=,; printf '%s' "${ROUNDS_JSON_LINES[*]}")"
        printf '  "skipped_rounds_focus": %s,\n' "$SKIPPED_ROUNDS"
        printf '  "ydotool_probe": %s\n' "$YDOTOOL_PROBE_JSON"
        printf '}\n'
    } >"$out"
}

# ---------------------------------------------------------------------------
# Self-test scenario (offline, no Wayland/X11 needed):
# 6 sends from KEY_MIX order; the 4th (Tab) misses the first attempt and is
# recovered by the resend; the 5th (Escape) misses both attempts.
# ---------------------------------------------------------------------------
declare -A SELFTEST_ATTEMPTS=()

hook_selftest_send_key() {
    local key="$1" idx="${SELFTEST_ATTEMPTS[$key]:-0}"
    idx=$((idx + 1))
    SELFTEST_ATTEMPTS[$key]="$idx"
    case "$key" in
        Tab)    if [[ "$idx" -ge 2 ]]; then printf 'CI_KEY name=Tab\n' >>"$marker_log"; fi ;;
        Escape) : ;; # never arrives
        *)      printf 'CI_KEY name=%s\n' "$key" >>"$marker_log" ;;
    esac
}

hook_selftest_poll_marker() {
    local key="$1" base="$2"
    [[ "$(marker_count "$marker_log" "$key")" -ge $((base + 1)) ]]
}

run_selftest_engine() {
    local artifact_dir="$1"
    INDIT_SELFTEST=1
    marker_log="$(mktemp)"
    : >"$marker_log"
    TOTAL_SENT=0 TOTAL_LOST=0 TOTAL_RESENT=0 SKIPPED_ROUNDS=0 YDOTOOL_PROBE_JSON='null'
    ROUNDS_JSON_LINES=()
    BACKEND_LABEL="selftest"
    KEYS_PER_ROUND=6; ROUNDS=1; INJECT_INTERVAL=0.01; MARKER_WAIT_ITERATIONS=1
    run_integrity_round 1
    local report="$artifact_dir/selftest-report.json"
    write_json_report "$report"
    # Engine assertions.
    [[ "$TOTAL_SENT" == "6" ]] || { printf 'selftest FAIL: sent=%s\n' "$TOTAL_SENT" >&2; return 1; }
    [[ "$TOTAL_LOST" == "1" ]] || { printf 'selftest FAIL: lost=%s\n' "$TOTAL_LOST" >&2; return 1; }
    [[ "$TOTAL_RESENT" == "1" ]] || { printf 'selftest FAIL: resent=%s\n' "$TOTAL_RESENT" >&2; return 1; }
    [[ "${#ROUND_LOST[@]}" == "1" && "${ROUND_LOST[0]}" == "Escape" ]] || { printf 'selftest FAIL: lost key=%s\n' "${ROUND_LOST[*]}" >&2; return 1; }
    python3 -c "import json; json.load(open('$report'))" || { printf 'selftest FAIL: invalid JSON\n' >&2; return 1; }
    printf 'selftest PASS (engine + report JSON) report=%s\n' "$report"
    rm -f "$marker_log"
    return 0
}
