"""R19-A result attribution tests.

The product result has three independent layers: execution outcome, scope
observation and host observation.  These tests drive the header-only
attribution helpers with deterministic fixtures and assert the source-level
contracts that keep the three layers from collapsing into a net-gain claim.
No host /proc, cgroup or ZRAM state is modified.
"""

import json
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
PRODUCT_C = (NATIVE / "product_clean.c").read_text()
PRODUCT_H = (NATIVE / "product_clean.h").read_text()
RESULT_H = (NATIVE / "result_attribution.h").read_text()
BRIDGE_C = (NATIVE / "balance_bridge.c").read_text()
CLI_C = (NATIVE / "memreduct_cli.c").read_text()
SMART_ZM = (ROOT / "src" / "smart_clean_ui.zm").read_text()
MAIN_ZM = (ROOT / "src" / "main.zm").read_text()

MIB = 1024 * 1024

HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include "result_attribution.h"

static struct mr_zram_dev make_dev(const char *name, int64_t used,
                                   int64_t orig, int64_t compr,
                                   int64_t failed_writes)
{
    struct mr_zram_dev d;
    memset(&d, 0, sizeof d);
    mr_ra_copy_str(d.name, sizeof d.name, name);
    d.present = 1;
    d.readable = 1;
    d.healthy = 1;
    d.in_swaps = 1;
    d.priority = 100;
    d.disksize = 1024LL * 1024 * 1024;
    d.limit = 512LL * 1024 * 1024;
    d.used = used;
    d.orig = orig;
    d.compr = compr;
    d.failed_reads = 0;
    d.failed_writes = failed_writes;
    d.swap_used_kb = used / 1024;
    d.ratio_centi = 200;
    mr_ra_copy_str(d.algorithm, sizeof d.algorithm, "zstd");
    return d;
}

int main(void)
{
    struct mr_ra_exec_facts f;
    memset(&f, 0, sizeof f);
    f.requested_bytes = 100;
    f.accepted_bytes = 100;
    f.batches = 1;
    f.batches_accepted = 1;
    printf("exec_accepted=%d\n", mr_ra_classify_execution(&f));
    f.accepted_bytes = 0;
    printf("exec_accepted_zero_observed=%d\n", mr_ra_classify_execution(&f));
    f.accepted_bytes = 50;
    printf("exec_accepted_partial_observed=%d\n", mr_ra_classify_execution(&f));
    f.accepted_bytes = 100;
    f.batches = 2;
    f.batches_accepted = 1;
    printf("exec_partial=%d\n", mr_ra_classify_execution(&f));
    f.batches = 1;
    f.batches_rejected = 1;
    printf("exec_partial_rejected=%d\n", mr_ra_classify_execution(&f));
    f.batches_rejected = 0;
    f.partial_observed_bytes = 1;
    printf("exec_partial_observed=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.requested_bytes = 100;
    f.accepted_bytes = 0;
    f.batches = 1;
    f.batches_accepted = 0;
    f.batches_rejected = 1;
    printf("exec_not_accepted=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.refused = 1;
    printf("exec_refused=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.cancelled = 1;
    printf("exec_cancelled=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.error = 1;
    printf("exec_error=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.telemetry_missing = 1;
    printf("exec_telemetry_missing=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    printf("exec_no_request=%d\n", mr_ra_classify_execution(&f));
    memset(&f, 0, sizeof f);
    f.batches = 1;
    f.batches_accepted = 0;
    f.batches_rejected = 1;
    printf("exec_rejected_zero_requested=%d\n", mr_ra_classify_execution(&f));
    printf("exec_name_accepted=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_ACCEPTED));
    printf("exec_name_partial=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_PARTIAL));
    printf("exec_name_not_accepted=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_NOT_ACCEPTED));
    printf("exec_name_refused=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_REFUSED));
    printf("exec_name_cancelled=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_CANCELLED));
    printf("exec_name_error=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_ERROR));
    printf("exec_name_telemetry_missing=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_TELEMETRY_MISSING));
    printf("exec_name_no_request=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_NO_REQUEST));
    printf("exec_name_none=%s\n", mr_ra_exec_outcome_name(MR_RA_EXEC_NONE));

    printf("scope_file_drop_host_unchanged=%d,%d,%d\n",
           mr_ra_scope_observed_change(1, -139LL * 1024 * 1024, 0, 0),
           mr_ra_host_observed_change(1, 0, 0),
           mr_ra_causal_attribution_possible());
    printf("scope_unchanged_host_rise=%d,%d,%d\n",
           mr_ra_scope_observed_change(1, 0, 0, 0),
           mr_ra_host_observed_change(1, 92LL * 1024 * 1024, 0),
           mr_ra_causal_attribution_possible());
    printf("swapcached_drop=%d,%d\n",
           mr_ra_host_observed_change(1, 0, -140LL * 1024 * 1024),
           mr_ra_causal_attribution_possible());
    printf("scope_invalid=%d,%d\n",
           mr_ra_scope_observed_change(0, -139LL * 1024 * 1024, 0, 0),
           mr_ra_host_observed_change(0, 92LL * 1024 * 1024, 0));

    struct mr_zram_dev before = make_dev("zram0", 600LL * 1024 * 1024,
                                         900LL * 1024 * 1024,
                                         400LL * 1024 * 1024, 0);
    struct mr_zram_dev after = make_dev("zram0", 500LL * 1024 * 1024,
                                        800LL * 1024 * 1024,
                                        350LL * 1024 * 1024, 0);
    struct mr_ra_zram_dev_obs obs;
    mr_ra_zram_device_delta(&before, &after, &obs);
    printf("zram_drop=%lld,%d,%d\n", (long long)obs.used_delta,
           obs.readable, obs.healthy);
    char text[4096];
    mr_ra_zram_devices_text(&obs, 1, text, sizeof text);
    printf("zram_drop_text=%s\n", text);

    after.used = 700LL * 1024 * 1024;
    mr_ra_zram_device_delta(&before, &after, &obs);
    printf("zram_increase=%lld\n", (long long)obs.used_delta);
    after.used = before.used;
    mr_ra_zram_device_delta(&before, &after, &obs);
    printf("zram_unchanged=%lld\n", (long long)obs.used_delta);
    mr_ra_zram_device_delta(&before, NULL, &obs);
    printf("zram_missing_after=%lld,%d,%lld,%lld\n",
           (long long)obs.used_delta, obs.readable,
           (long long)obs.used_before, (long long)obs.used_after);
    after.readable = 0;
    mr_ra_zram_device_delta(&before, &after, &obs);
    printf("zram_unreadable_after=%lld,%d,%lld,%lld\n",
           (long long)obs.used_delta, obs.readable,
           (long long)obs.used_before, (long long)obs.used_after);
    after.readable = 1;
    mr_ra_zram_device_delta(NULL, &after, &obs);
    printf("zram_missing_before=%lld,%d,%lld,%lld\n",
           (long long)obs.used_delta, obs.readable,
           (long long)obs.used_before, (long long)obs.used_after);

    struct mr_zram_dev fbefore = make_dev("zram1", 600LL * 1024 * 1024,
                                          900LL * 1024 * 1024,
                                          400LL * 1024 * 1024, 138824);
    struct mr_zram_dev fafter = fbefore;
    fafter.failed_writes = 138825;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_writes_grow=%lld,%d\n",
           (long long)obs.failed_writes_delta, obs.failed_writes_delta_valid);
    fafter.failed_writes = 138824;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_writes_same=%lld,%d\n",
           (long long)obs.failed_writes_delta, obs.failed_writes_delta_valid);
    fafter.failed_writes = 0;
    fbefore.failed_reads = 77;
    fafter.failed_reads = 0;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_writes_reset=%lld,%d\n",
           (long long)obs.failed_writes_delta, obs.failed_writes_delta_valid);
    mr_ra_zram_devices_text(&obs, 1, text, sizeof text);
    printf("zram_failed_writes_reset_text=%s\n", text);
    char fjson[4096];
    mr_ra_zram_devices_json(&obs, 1, fjson, sizeof fjson);
    printf("zram_failed_writes_reset_json=%s\n", fjson);
    fbefore.failed_reads = 77;
    fafter.failed_reads = 78;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_reads_grow=%lld,%d\n",
           (long long)obs.failed_reads_delta, obs.failed_reads_delta_valid);
    fafter.failed_reads = 0;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_reads_reset=%lld,%d\n",
           (long long)obs.failed_reads_delta, obs.failed_reads_delta_valid);
    fafter.readable = 0;
    mr_ra_zram_device_delta(&fbefore, &fafter, &obs);
    printf("zram_failed_unreadable=%lld,%d,%lld,%d\n",
           (long long)obs.failed_reads_delta, obs.failed_reads_delta_valid,
           (long long)obs.failed_writes_delta, obs.failed_writes_delta_valid);

    struct mr_ra_zram_dev_obs multi[2];
    mr_ra_zram_dev_obs_init(&multi[0]);
    mr_ra_zram_dev_obs_init(&multi[1]);
    mr_ra_copy_str(multi[0].name, sizeof multi[0].name, "zram0");
    multi[0].readable = 1;
    multi[0].healthy = 1;
    multi[0].used_before = 600LL * 1024 * 1024;
    multi[0].used_after = 500LL * 1024 * 1024;
    multi[0].used_delta = -100LL * 1024 * 1024;
    multi[0].used_delta_valid = 1;
    multi[0].ratio_centi = 225;
    mr_ra_copy_str(multi[0].algorithm, sizeof multi[0].algorithm, "zstd");
    mr_ra_copy_str(multi[1].name, sizeof multi[1].name, "zram1");
    multi[1].readable = 1;
    multi[1].healthy = 1;
    multi[1].used_before = 430LL * 1024 * 1024;
    multi[1].used_after = 450LL * 1024 * 1024;
    multi[1].used_delta = 20LL * 1024 * 1024;
    multi[1].used_delta_valid = 1;
    multi[1].ratio_centi = 200;
    mr_ra_copy_str(multi[1].algorithm, sizeof multi[1].algorithm, "lz4");
    char json[32768];
    mr_ra_zram_devices_json(multi, 2, json, sizeof json);
    printf("multi_json=%s\n", json);
    mr_ra_zram_devices_text(multi, 2, text, sizeof text);
    printf("multi_text=%s\n", text);

    struct mr_ra_zram_dev_obs many[16];
    for (int i = 0; i < 16; i++) {
        mr_ra_zram_dev_obs_init(&many[i]);
        snprintf(many[i].name, sizeof many[i].name, "zram%d", i);
        many[i].readable = 1;
        many[i].healthy = 1;
        many[i].used_before = (100 + i) * 1024LL * 1024;
        many[i].used_after = (90 + i) * 1024LL * 1024;
        many[i].used_delta = -10LL * 1024 * 1024;
        many[i].ratio_centi = 200;
        mr_ra_copy_str(many[i].algorithm, sizeof many[i].algorithm, "zstd");
    }
    int many_rc = mr_ra_zram_devices_json(many, 16, json, sizeof json);
    printf("many_rc=%d\n", many_rc);
    printf("many_len=%zu\n", strlen(json));
    printf("many_json=%s\n", json);
    char compact[4096];
    int compact_rc = mr_ra_zram_devices_text_compact(many, 16, 3,
                                                     compact, sizeof compact);
    printf("compact_rc=%d\n", compact_rc);
    printf("compact_text=%s\n", compact);

    int64_t delta = -1;
    int known = mr_ra_delta_known(100, 40, &delta);
    printf("delta_known=%d,%lld\n", known, (long long)delta);
    known = mr_ra_delta_known(-1, 40, &delta);
    printf("delta_unknown_pair=%d,%lld\n", known, (long long)delta);
    char buf[32];
    mr_ra_delta_text(-1, buf, sizeof buf);
    printf("delta_text_unknown=%s\n", buf);
    mr_ra_delta_text(-29LL * 1024 * 1024, buf, sizeof buf);
    printf("delta_text_negative=%s\n", buf);
    mr_ra_delta_text(92LL * 1024 * 1024, buf, sizeof buf);
    printf("delta_text_positive=%s\n", buf);

    struct mr_ra_delta dp = mr_ra_delta_pair(100, 99);
    printf("delta_pair_minus_one=%d,%lld\n", dp.valid, (long long)dp.value);
    char dbuf[32];
    mr_ra_delta_text_valid(dp.value, dp.valid, dbuf, sizeof dbuf);
    printf("delta_text_valid_minus_one=%s\n", dbuf);
    dp = mr_ra_delta_pair(-1, 40);
    printf("delta_pair_unknown=%d,%lld\n", dp.valid, (long long)dp.value);
    mr_ra_delta_text_valid(dp.value, dp.valid, dbuf, sizeof dbuf);
    printf("delta_text_valid_unknown=%s\n", dbuf);

    int64_t cd = -1;
    int cok = mr_ra_counter_delta(100, 90, &cd);
    printf("counter_reset=%d,%lld\n", cok, (long long)cd);
    cok = mr_ra_counter_delta(100, 100, &cd);
    printf("counter_same=%d,%lld\n", cok, (long long)cd);
    cok = mr_ra_counter_delta(100, 101, &cd);
    printf("counter_grow=%d,%lld\n", cok, (long long)cd);
    cok = mr_ra_counter_delta(-1, 5, &cd);
    printf("counter_unknown_before=%d,%lld\n", cok, (long long)cd);
    cok = mr_ra_counter_delta(5, -1, &cd);
    printf("counter_unknown_after=%d,%lld\n", cok, (long long)cd);

    struct mr_ra_counter_accum acc;
    mr_ra_counter_accum_init(&acc);
    mr_ra_counter_accum_add(&acc, -1);
    mr_ra_counter_accum_add(&acc, 12);
    mr_ra_counter_accum_add(&acc, 8);
    printf("host_accum_unknown_first=%lld\n",
           (long long)mr_ra_counter_accum_result(&acc));
    mr_ra_counter_accum_init(&acc);
    mr_ra_counter_accum_add(&acc, 12);
    mr_ra_counter_accum_add(&acc, -1);
    mr_ra_counter_accum_add(&acc, 8);
    printf("host_accum_unknown_middle=%lld\n",
           (long long)mr_ra_counter_accum_result(&acc));
    mr_ra_counter_accum_init(&acc);
    mr_ra_counter_accum_add(&acc, 12);
    mr_ra_counter_accum_add(&acc, 8);
    printf("host_accum_all_valid=%lld\n",
           (long long)mr_ra_counter_accum_result(&acc));
    mr_ra_counter_accum_init(&acc);
    printf("host_accum_no_observation=%lld\n",
           (long long)mr_ra_counter_accum_result(&acc));

    struct mr_ra_zram_dev_obs deg;
    mr_ra_zram_dev_obs_init(&deg);
    mr_ra_copy_str(deg.name, sizeof deg.name, "zram1");
    deg.readable = 1;
    deg.healthy = 1;
    deg.degraded = 1;
    deg.used_before = 341942272;
    deg.used_after = 341942272;
    deg.used_delta = 0;
    deg.used_delta_valid = 1;
    deg.ratio_centi = 300;
    deg.failed_writes_before = 138824;
    deg.failed_writes_after = 138824;
    deg.failed_writes_delta = 0;
    deg.failed_writes_delta_valid = 1;
    char degtext[1024];
    mr_ra_zram_devices_text(&deg, 1, degtext, sizeof degtext);
    printf("degraded_text=%s\n", degtext);
    deg.failed_writes_before = -1;
    deg.failed_writes_after = -1;
    deg.failed_writes_delta = -1;
    deg.failed_writes_delta_valid = 0;
    mr_ra_zram_devices_text(&deg, 1, degtext, sizeof degtext);
    printf("degraded_unknown_text=%s\n", degtext);

    struct mr_ra_zram_dev_obs worst[16];
    for (int i = 0; i < 16; i++) {
        mr_ra_zram_dev_obs_init(&worst[i]);
        memset(worst[i].name, 'x', sizeof worst[i].name - 1);
        worst[i].name[sizeof worst[i].name - 1] = '\0';
        worst[i].name[0] = '"';
        worst[i].name[1] = '\\';
        memset(worst[i].algorithm, 'y', sizeof worst[i].algorithm - 1);
        worst[i].algorithm[sizeof worst[i].algorithm - 1] = '\0';
        worst[i].algorithm[0] = '"';
        worst[i].algorithm[1] = '\\';
        worst[i].readable = 1;
        worst[i].healthy = 1;
        worst[i].degraded = 1;
        worst[i].in_swaps = 1;
        worst[i].priority = -2147483647 - 1;
        worst[i].disksize = INT64_MIN;
        worst[i].limit = INT64_MAX;
        worst[i].used_before = INT64_MIN;
        worst[i].used_after = INT64_MAX;
        worst[i].used_delta = INT64_MIN;
        worst[i].used_delta_valid = 1;
        worst[i].orig_before = INT64_MIN;
        worst[i].orig_after = INT64_MAX;
        worst[i].orig_delta = INT64_MIN;
        worst[i].orig_delta_valid = 1;
        worst[i].compr_before = INT64_MIN;
        worst[i].compr_after = INT64_MAX;
        worst[i].compr_delta = INT64_MIN;
        worst[i].compr_delta_valid = 1;
        worst[i].failed_reads_before = INT64_MIN;
        worst[i].failed_reads_after = INT64_MAX;
        worst[i].failed_reads_delta = INT64_MIN;
        worst[i].failed_reads_delta_valid = 1;
        worst[i].failed_writes_before = INT64_MIN;
        worst[i].failed_writes_after = INT64_MAX;
        worst[i].failed_writes_delta = INT64_MIN;
        worst[i].failed_writes_delta_valid = 1;
        worst[i].swap_used_before_kb = INT64_MIN;
        worst[i].swap_used_after_kb = INT64_MAX;
        worst[i].swap_used_delta_kb = INT64_MIN;
        worst[i].swap_used_delta_valid = 1;
        worst[i].ratio_centi = INT64_MAX;
    }
    char big[32768];
    size_t worst_need = mr_ra_zram_devices_json_required(worst, 16);
    int worst_rc = mr_ra_zram_devices_json(worst, 16, big, sizeof big);
    printf("worst_need=%zu\n", worst_need);
    printf("worst_rc=%d\n", worst_rc);
    printf("worst_len=%zu\n", strlen(big));
    printf("worst_json=%s\n", big);
    char small[8192];
    int small_rc = mr_ra_zram_devices_json(worst, 16, small, sizeof small);
    printf("small_rc=%d\n", small_rc);
    printf("small_empty=%d\n", small[0] == '\0');

    printf("stop_refusal_busy=%d\n", mr_ra_stop_is_refusal("busy"));
    printf("stop_refusal_not_delegated=%d\n", mr_ra_stop_is_refusal("not_delegated"));
    printf("stop_refusal_wrong_owner=%d\n", mr_ra_stop_is_refusal("wrong_owner"));
    printf("stop_refusal_no_target=%d\n", mr_ra_stop_is_refusal("no_target"));
    printf("stop_refusal_budget_spent=%d\n", mr_ra_stop_is_refusal("budget_spent"));
    printf("stop_refusal_target_met=%d\n", mr_ra_stop_is_refusal("target_met"));
    printf("stop_refusal_refault_high=%d\n", mr_ra_stop_is_refusal("refault_high"));
    printf("stop_refusal_refault_unknown=%d\n", mr_ra_stop_is_refusal("refault_unknown"));
    printf("stop_error_write=%d\n", mr_ra_stop_is_error("write_error"));
    printf("stop_error_short=%d\n", mr_ra_stop_is_error("short_write"));
    printf("stop_error_identity=%d\n", mr_ra_stop_is_error("identity_changed"));
    printf("stop_error_no_target=%d\n", mr_ra_stop_is_error("no_target"));
    return 0;
}
'''

LEGACY_HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include "product_clean.h"

int main(void)
{
    printf("legacy_enum=%d,%d,%d,%d,%d,%d,%d,%d\n",
           MR_PC_OUTCOME_NONE, MR_PC_OUTCOME_TARGET_MET,
           MR_PC_OUTCOME_PARTIAL_GAIN, MR_PC_OUTCOME_NO_MEASURED_GAIN,
           MR_PC_OUTCOME_REFUSED, MR_PC_OUTCOME_CANCELLED,
           MR_PC_OUTCOME_ERROR, MR_PC_OUTCOME_TELEMETRY_MISSING);
    struct mr_pc_result oldr;
    memset(&oldr, 0, sizeof oldr);
    oldr.outcome = MR_PC_OUTCOME_PARTIAL_GAIN;
    mr_ra_copy_str(oldr.outcome_name, sizeof oldr.outcome_name, "partial_gain");
    printf("legacy_name=%s\n", mr_pc_outcome_name(&oldr));
    oldr.outcome = MR_PC_OUTCOME_TELEMETRY_MISSING;
    oldr.outcome_name[0] = '\0';
    printf("legacy_fallback=%s\n", mr_pc_outcome_name(&oldr));

    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    r.outcome = MR_PC_OUTCOME_PARTIAL_GAIN;
    mr_ra_copy_str(r.outcome_name, sizeof r.outcome_name, "partial_gain");
    r.execution_outcome = MR_RA_EXEC_ACCEPTED;
    mr_ra_copy_str(r.execution_outcome_name, sizeof r.execution_outcome_name,
                   "accepted");
    printf("execution_name=%s\n", mr_pc_execution_outcome_name(&r));
    printf("v2_legacy_name=%s\n", mr_pc_outcome_name_v2(&r));

    struct mr_pc_config cfg;
    mr_pc_config_default(&cfg);
    cfg.mode = MR_PC_QUICK;
    cfg.max_request_bytes = 1;
    struct mr_pc_result_v2 run;
    memset(&run, 0, sizeof run);
    int rc = mr_pc_run_v2(&cfg, &run);
    printf("v2_no_request=%d,%d,%s,%s,%s,%d\n", rc,
           run.execution_outcome, run.execution_outcome_name, run.stop,
           run.host_counter_window, run.host_counter_samples);

    struct mr_pc_config cfg2;
    mr_pc_config_default(&cfg2);
    cfg2.mode = MR_PC_QUICK;
    cfg2.target_kind = MR_PC_TARGET_USED;
    cfg2.target_bytes = 1ull << 62;
    struct mr_pc_result_v2 run2;
    memset(&run2, 0, sizeof run2);
    int rc2 = mr_pc_run_v2(&cfg2, &run2);
    printf("v2_target_met=%d,%d,%s,%s\n", rc2,
           run2.execution_outcome, run2.execution_outcome_name, run2.stop);
    return 0;
}
"""

ABI_HARNESS = r"""
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "r18_product_clean.h"

int main(void)
{
    struct mr_pc_config cfg;
    mr_pc_config_default(&cfg);
    cfg.mode = MR_PC_QUICK;
    cfg.max_request_bytes = 1;

    struct {
        unsigned char before[64];
        struct mr_pc_result r;
        unsigned char after[64];
    } guard;
    memset(&guard, 0xA5, sizeof guard);
    int rc = mr_pc_run(&cfg, &guard.r);
    int before_ok = 1, after_ok = 1;
    for (size_t i = 0; i < sizeof guard.before; i++)
        if (guard.before[i] != 0xA5) before_ok = 0;
    for (size_t i = 0; i < sizeof guard.after; i++)
        if (guard.after[i] != 0xA5) after_ok = 0;
    printf("abi_run_rc=%d\n", rc);
    printf("abi_run_canary=%d,%d\n", before_ok, after_ok);
    printf("abi_old_size=%zu\n", sizeof(struct mr_pc_result));
    printf("abi_old_offsets=%zu,%zu,%zu\n",
           offsetof(struct mr_pc_result, outcome),
           offsetof(struct mr_pc_result, outcome_name),
           offsetof(struct mr_pc_result, batches_rejected));
    printf("abi_old_status=%d\n", guard.r.status);
    printf("abi_old_outcome=%d\n", guard.r.outcome);
    printf("abi_old_outcome_name=%s\n", mr_pc_outcome_name(&guard.r));
    printf("abi_old_stop=%s\n", mr_pc_stop_name(&guard.r));

    struct {
        unsigned char before[64];
        struct mr_pc_result r;
        unsigned char after[64];
    } guard2;
    memset(&guard2, 0x5A, sizeof guard2);
    int brc = mr_pc_begin(&cfg);
    int frc = mr_pc_finish(&guard2.r);
    int before2 = 1, after2 = 1;
    for (size_t i = 0; i < sizeof guard2.before; i++)
        if (guard2.before[i] != 0x5A) before2 = 0;
    for (size_t i = 0; i < sizeof guard2.after; i++)
        if (guard2.after[i] != 0x5A) after2 = 0;
    printf("abi_finish=%d,%d,%d,%d\n", brc, frc, before2, after2);
    const struct mr_pc_result *last = mr_pc_last();
    printf("abi_last=%d,%s\n", last != NULL,
           last != NULL ? mr_pc_stop_name(last) : "none");
    return 0;
}
"""

NEW_SIZE_HARNESS = r"""
#include <stddef.h>
#include <stdio.h>
#include "product_clean.h"

int main(void)
{
    printf("new_old_size=%zu\n", sizeof(struct mr_pc_result));
    printf("new_v2_size=%zu\n", sizeof(struct mr_pc_result_v2));
    printf("new_old_offsets=%zu,%zu,%zu\n",
           offsetof(struct mr_pc_result, outcome),
           offsetof(struct mr_pc_result, outcome_name),
           offsetof(struct mr_pc_result, batches_rejected));
    return 0;
}
"""


class R19ResultAttributionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(cls._tmp.name)
        src = root / "r19_harness.c"
        src.write_text(HARNESS)
        cls._bin = root / "r19_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(src), "-o", str(cls._bin)],
            check=True, capture_output=True, text=True,
        )
        out = subprocess.run([str(cls._bin)], check=True,
                             capture_output=True, text=True).stdout
        cls.values = {}
        for line in out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value
        legacy_src = root / "r19_legacy_harness.c"
        legacy_src.write_text(LEGACY_HARNESS)
        legacy_bin = root / "r19_legacy_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(legacy_src),
             str(NATIVE / "product_clean.c"),
             str(NATIVE / "balance_exec.c"),
             str(NATIVE / "anon_reclaim.c"),
             str(NATIVE / "balance_reclaim.c"),
             str(NATIVE / "balance_policy.c"),
             "-o", str(legacy_bin)],
            check=True, capture_output=True, text=True,
        )
        legacy_out = subprocess.run([str(legacy_bin)], check=True,
                                    capture_output=True, text=True).stdout
        for line in legacy_out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value

        abi_src = root / "r19_abi_harness.c"
        abi_src.write_text(ABI_HARNESS)
        abi_bin = root / "r19_abi_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(ROOT / "tests" / "fixtures"),
             str(abi_src),
             str(NATIVE / "product_clean.c"),
             str(NATIVE / "balance_exec.c"),
             str(NATIVE / "anon_reclaim.c"),
             str(NATIVE / "balance_reclaim.c"),
             str(NATIVE / "balance_policy.c"),
             "-o", str(abi_bin)],
            check=True, capture_output=True, text=True,
        )
        abi_out = subprocess.run([str(abi_bin)], check=True,
                                 capture_output=True, text=True).stdout
        for line in abi_out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value

        size_src = root / "r19_new_size_harness.c"
        size_src.write_text(NEW_SIZE_HARNESS)
        size_bin = root / "r19_new_size_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(size_src),
             "-o", str(size_bin)],
            check=True, capture_output=True, text=True,
        )
        size_out = subprocess.run([str(size_bin)], check=True,
                                  capture_output=True, text=True).stdout
        for line in size_out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_execution_outcome_is_execution_only(self):
        v = self.values
        self.assertEqual(v["exec_accepted"], "8")
        self.assertEqual(v["exec_accepted_zero_observed"], "8")
        self.assertEqual(v["exec_accepted_partial_observed"], "8")
        self.assertEqual(v["exec_not_accepted"], "6")
        self.assertEqual(v["exec_partial"], "7")
        self.assertEqual(v["exec_partial_rejected"], "7")
        self.assertEqual(v["exec_partial_observed"], "7")
        self.assertEqual(v["exec_refused"], "1")
        self.assertEqual(v["exec_cancelled"], "3")
        self.assertEqual(v["exec_error"], "4")
        self.assertEqual(v["exec_telemetry_missing"], "2")
        self.assertEqual(v["exec_no_request"], "5")
        self.assertEqual(v["exec_rejected_zero_requested"], "6")
        self.assertEqual(v["exec_name_accepted"], "accepted")
        self.assertEqual(v["exec_name_partial"], "partial")
        self.assertEqual(v["exec_name_not_accepted"], "not_accepted")
        self.assertEqual(v["exec_name_refused"], "refused")
        self.assertEqual(v["exec_name_cancelled"], "cancelled")
        self.assertEqual(v["exec_name_error"], "error")
        self.assertEqual(v["exec_name_telemetry_missing"], "telemetry_missing")
        self.assertEqual(v["exec_name_no_request"], "no_request")
        self.assertEqual(v["exec_name_none"], "none")
        # The classifier takes execution facts only: no scope/host inputs.
        classifier = RESULT_H.split("static inline int mr_ra_classify_execution")[1].split("/* Stop names that mean")[0]
        self.assertNotIn("observed_file_bytes", classifier)
        self.assertNotIn("mem_available", classifier)
        self.assertNotIn("swap_cached", classifier)
        self.assertNotIn("zram", classifier)
        # Product wiring keeps accepted_bytes as the backend's measured
        # reduction and feeds batch-level acceptance facts to the classifier.
        self.assertIn("partial_observed = (int64_t)er.observed_on_reject_bytes;", PRODUCT_C)
        self.assertIn("accepted = (int64_t)er.accepted_bytes;", PRODUCT_C)
        self.assertIn("pc.batches_accepted += er.batches_accepted;", PRODUCT_C)
        self.assertIn("pc.batches_accepted += ar.batches_accepted;", PRODUCT_C)
        self.assertIn("if (f->batches == 0) return MR_RA_EXEC_NO_REQUEST;", RESULT_H)
        self.assertIn("if (f->batches_accepted == 0) return MR_RA_EXEC_NOT_ACCEPTED;", RESULT_H)
        self.assertIn("facts.batches_accepted = pc.batches_accepted;", PRODUCT_C)
        self.assertIn("if (swap_out_d > (accepted / mr_pc_page_size()) * 2 + 1000) {", PRODUCT_C)
        self.assertIn("facts.partial_observed_bytes = pc.res.partial_observed_bytes;", PRODUCT_C)
        self.assertIn("facts.cancelled = pc.cancelled;", PRODUCT_C)
        self.assertIn("facts.error = stop_error;", PRODUCT_C)
        self.assertIn('facts.telemetry_missing = strcmp(pc.res.stop, "telemetry_missing") == 0;', PRODUCT_C)
        self.assertIn("facts.refused = pc.res.batches == 0", PRODUCT_C)
        self.assertIn("mr_ra_stop_is_refusal(pc.res.stop)", PRODUCT_C)
        self.assertIn("mr_ra_stop_is_error(pc.res.stop)", PRODUCT_C)
        self.assertIn('strcmp(stop, "refault_high") == 0', RESULT_H)
        self.assertIn('strcmp(stop, "refault_unknown") == 0', RESULT_H)
        self.assertEqual(v["stop_refusal_busy"], "1")
        self.assertEqual(v["stop_refusal_not_delegated"], "1")
        self.assertEqual(v["stop_refusal_wrong_owner"], "1")
        self.assertEqual(v["stop_refusal_no_target"], "0")
        self.assertEqual(v["stop_refusal_budget_spent"], "0")
        self.assertEqual(v["stop_refusal_target_met"], "0")
        self.assertEqual(v["stop_refusal_refault_high"], "1")
        self.assertEqual(v["stop_refusal_refault_unknown"], "1")
        self.assertEqual(v["stop_error_write"], "1")
        self.assertEqual(v["stop_error_short"], "1")
        self.assertEqual(v["stop_error_identity"], "1")
        self.assertEqual(v["stop_error_no_target"], "0")
        # Product-layer integration: zero batches with no work is no_request,
        # not refused.
        self.assertTrue(v["v2_no_request"].startswith("0,5,no_request,"),
                        v["v2_no_request"])
        self.assertTrue(v["v2_target_met"].startswith("0,5,no_request,"),
                        v["v2_target_met"])
        self.assertEqual(v["v2_target_met"].split(",")[3], "target_met")

    def test_scope_file_drop_with_host_unchanged_is_not_net_gain(self):
        self.assertEqual(self.values["scope_file_drop_host_unchanged"], "1,0,0")

    def test_scope_unchanged_with_host_rise_is_natural_drift(self):
        self.assertEqual(self.values["scope_unchanged_host_rise"], "0,1,0")

    def test_unrelated_zram_used_drop_is_host_observation_only(self):
        self.assertEqual(self.values["zram_drop"], "-104857600,1,1")
        self.assertIn("zram0 used 600.0 MiB -> 500.0 MiB (-100.0 MiB)", self.values["zram_drop_text"])
        self.assertIn("ratio 2.0:1", self.values["zram_drop_text"])
        self.assertNotIn("net", self.values["zram_drop_text"].lower())

    def test_zram_used_increase_decrease_unchanged_missing(self):
        v = self.values
        self.assertEqual(v["zram_increase"], "104857600")
        self.assertEqual(v["zram_unchanged"], "0")
        self.assertEqual(v["zram_missing_after"], "-1,0,629145600,-1")
        self.assertEqual(v["zram_unreadable_after"], "-1,0,629145600,-1")
        self.assertEqual(v["zram_missing_before"], "-1,1,-1,629145600")

    def test_zram_failed_counter_reset_is_unknown(self):
        v = self.values
        self.assertEqual(v["zram_failed_writes_grow"], "1,1")
        self.assertEqual(v["zram_failed_writes_same"], "0,1")
        self.assertEqual(v["zram_failed_writes_reset"], "-1,0")
        self.assertEqual(v["zram_failed_reads_grow"], "1,1")
        self.assertEqual(v["zram_failed_reads_reset"], "-1,0")
        self.assertEqual(v["zram_failed_unreadable"], "-1,0,-1,0")
        self.assertIn("new_failed_writes unknown", v["zram_failed_writes_reset_text"])
        self.assertNotIn("new_failed_writes -", v["zram_failed_writes_reset_text"])
        parsed = json.loads(v["zram_failed_writes_reset_json"])
        self.assertEqual(parsed[0]["failed_writes_delta"], -1)
        self.assertEqual(parsed[0]["failed_writes_delta_valid"], 0)
        self.assertEqual(parsed[0]["failed_reads_delta"], -1)
        self.assertEqual(parsed[0]["failed_reads_delta_valid"], 0)
        self.assertIn("mr_ra_counter_delta_pair(src_before->failed_reads", RESULT_H)
        self.assertIn("mr_ra_counter_delta_pair(src_before->failed_writes", RESULT_H)

    def test_swapcached_drop_without_causal_evidence(self):
        self.assertEqual(self.values["swapcached_drop"], "1,0")
        self.assertEqual(self.values["scope_invalid"], "0,0")

    def test_psi_refault_pswpout_stop_gates_unchanged(self):
        for stop in ("psi_rose", "refault", "swap_io", "disk_swap_active",
                     "zram_unhealthy", "no_anon", "pressure_worse",
                     "pressure_baseline", "telemetry_missing", "cancelled",
                     "error"):
            self.assertIn(f'pc_set_stop("{stop}")', PRODUCT_C,
                          f"stop gate {stop} must remain in product_clean.c")
        self.assertIn("MR_BAL_EXEC_STOP_LOW_YIELD", PRODUCT_C)
        self.assertIn('return "no_gain"', PRODUCT_C)

    def test_host_swap_refault_and_cli_unknown_stay_minus_one(self):
        self.assertIn("r->swap_in_pages = r->swap_out_pages = -1;", PRODUCT_C)
        self.assertIn("r->refault_anon_pages = r->refault_file_pages = -1;", PRODUCT_C)
        self.assertIn("pc.host_swap_in_before = m.pswpin;", PRODUCT_C)
        self.assertIn("pc.host_swap_out_before = m.pswpout;", PRODUCT_C)
        self.assertIn("pc.host_refault_anon_before = m.refault_anon;", PRODUCT_C)
        self.assertIn("pc.host_refault_file_before = m.refault_file;", PRODUCT_C)
        self.assertIn("mr_ra_counter_delta(pc.host_swap_in_before", PRODUCT_C)
        self.assertIn("mr_ra_counter_delta(pc.host_swap_out_before", PRODUCT_C)
        self.assertIn("mr_ra_counter_delta(pc.host_refault_anon_before", PRODUCT_C)
        self.assertIn("mr_ra_counter_delta(pc.host_refault_file_before", PRODUCT_C)
        self.assertIn("pc.res.host_counter_samples = pc.host_counter_begin_valid + after_vmstat;", PRODUCT_C)
        self.assertIn('"round_before_after"', PRODUCT_C)
        self.assertIn("if (bytes == -1 || bytes == INT64_MIN)", CLI_C)
        v = self.values
        self.assertEqual(v["host_accum_unknown_first"], "-1")
        self.assertEqual(v["host_accum_unknown_middle"], "-1")
        self.assertEqual(v["host_accum_all_valid"], "20")
        self.assertEqual(v["host_accum_no_observation"], "-1")
        parts = v["v2_no_request"].split(",")
        self.assertEqual(parts[4], "round_before_after")
        self.assertGreaterEqual(int(parts[5]), 0)
        self.assertLessEqual(int(parts[5]), 2)
        self.assertIn("host_counter_window", CLI_C)
        self.assertIn("host_counter_samples", CLI_C)
        self.assertIn("host_counter_window", SMART_ZM)
        self.assertIn("host_counter_samples", SMART_ZM)
        self.assertIn("host_counter_window", MAIN_ZM)
        self.assertIn("host_counter_samples", MAIN_ZM)
        self.assertNotIn("mr_ra_counter_accum_add(&pc.host_swap_in", PRODUCT_C)

    def test_30_60_300_observations_keep_observing_missing_and_negative(self):
        self.assertIn("pub fn observation_text", SMART_ZM)
        self.assertIn("test_r19_observation_text_distinguishes_states", SMART_ZM)
        self.assertIn("observing", SMART_ZM)
        self.assertIn("观测中", SMART_ZM)
        self.assertEqual(self.values["delta_text_unknown"], "unknown")
        self.assertEqual(self.values["delta_text_negative"], "-29.0 MiB")
        self.assertEqual(self.values["delta_text_positive"], "+92.0 MiB")
        self.assertEqual(self.values["delta_known"], "1,-60")
        self.assertEqual(self.values["delta_unknown_pair"], "0,-1")
        self.assertIn("host_settled_30s_delta", SMART_ZM)
        self.assertIn("host_settled_60s_delta", SMART_ZM)
        self.assertIn("host_settled_300s_delta", SMART_ZM)
        self.assertIn("elif hv == -1:", MAIN_ZM)
        self.assertIn("if settled == -1:", MAIN_ZM)

    def test_multiple_zram_devices_reported_per_device_without_wrong_sums(self):
        v = self.values
        self.assertIn('"name":"zram0"', v["multi_json"])
        self.assertIn('"name":"zram1"', v["multi_json"])
        self.assertIn('"used_delta":-104857600', v["multi_json"])
        self.assertIn('"used_delta":20971520', v["multi_json"])
        self.assertNotIn("total", v["multi_json"].lower())
        self.assertNotIn("sum", v["multi_json"].lower())
        self.assertIn("zram0 used 600.0 MiB -> 500.0 MiB (-100.0 MiB)", v["multi_text"])
        self.assertIn("zram1 used 430.0 MiB -> 450.0 MiB (+20.0 MiB)", v["multi_text"])
        self.assertEqual(v["many_rc"], "0")
        self.assertGreater(int(v["many_len"]), 8192)
        for i in range(16):
            self.assertIn(f'"name":"zram{i}"', v["many_json"])
        parsed = json.loads(v["many_json"])
        self.assertEqual(len(parsed), 16)
        self.assertEqual(parsed[0]["name"], "zram0")
        self.assertEqual(parsed[15]["name"], "zram15")
        self.assertEqual(v["compact_rc"], "0")
        self.assertIn("zram0", v["compact_text"])
        self.assertIn("zram2", v["compact_text"])
        self.assertNotIn("zram3", v["compact_text"])
        self.assertIn("degraded", v["compact_text"])
        self.assertIn("new_failed_writes", v["compact_text"])

    def test_zram_json_16_devices_long_names_max_values_and_no_truncation(self):
        v = self.values
        self.assertEqual(v["worst_rc"], "0")
        self.assertLessEqual(int(v["worst_need"]), 32768)
        self.assertEqual(int(v["worst_len"]) + 1, int(v["worst_need"]))
        parsed = json.loads(v["worst_json"])
        self.assertEqual(len(parsed), 16)
        self.assertEqual(parsed[0]["name"], '"\\' + "x" * 29)
        self.assertEqual(parsed[0]["algorithm"], '"\\' + "y" * 29)
        self.assertEqual(parsed[0]["disksize"], -(2 ** 63))
        self.assertEqual(parsed[0]["limit"], 2 ** 63 - 1)
        self.assertEqual(parsed[0]["used_delta"], -(2 ** 63))
        self.assertEqual(parsed[0]["used_delta_valid"], 1)
        self.assertEqual(parsed[15]["name"], '"\\' + "x" * 29)
        self.assertEqual(v["small_rc"], "-1")
        self.assertEqual(v["small_empty"], "1")

    def test_zram_degraded_and_historical_failed_writes_are_visible(self):
        v = self.values
        self.assertIn("operational healthy", v["degraded_text"])
        self.assertIn("degraded yes", v["degraded_text"])
        self.assertIn("failed_writes 138824", v["degraded_text"])
        self.assertIn("new_failed_writes 0", v["degraded_text"])
        self.assertIn("failed_writes unknown", v["degraded_unknown_text"])
        self.assertIn("new_failed_writes unknown", v["degraded_unknown_text"])

    def test_valid_minus_one_delta_is_not_unknown(self):
        v = self.values
        self.assertEqual(v["delta_pair_minus_one"], "1,-1")
        self.assertEqual(v["delta_text_valid_minus_one"], "-1 B")
        self.assertEqual(v["delta_pair_unknown"], "0,-1")
        self.assertEqual(v["delta_text_valid_unknown"], "unknown")
        self.assertEqual(v["delta_text_unknown"], "unknown")

    def test_scope_refault_counter_reset_is_unknown(self):
        v = self.values
        self.assertEqual(v["counter_reset"], "0,-1")
        self.assertEqual(v["counter_same"], "1,0")
        self.assertEqual(v["counter_grow"], "1,1")
        self.assertEqual(v["counter_unknown_before"], "0,-1")
        self.assertEqual(v["counter_unknown_after"], "0,-1")
        self.assertIn("mr_ra_counter_delta(s->initial_refault_file, st.refault_file", PRODUCT_C)
        self.assertIn("mr_ra_counter_delta(s->initial_refault_anon, st.refault_anon", PRODUCT_C)

    def test_legacy_outcome_api_keeps_old_values_and_names(self):
        v = self.values
        self.assertEqual(v["legacy_enum"], "0,1,2,3,4,5,6,7")
        self.assertEqual(v["legacy_name"], "partial_gain")
        self.assertEqual(v["execution_name"], "accepted")
        self.assertEqual(v["legacy_fallback"], "telemetry_missing")
        self.assertIn("return r != NULL ? r->outcome : -1;", BRIDGE_C)
        self.assertIn("return r != NULL ? r->execution_outcome : -1;", BRIDGE_C)
        self.assertIn("return mr_pc_outcome_name_v2(mr_pc_last_v2());", BRIDGE_C)
        self.assertIn("return mr_pc_execution_outcome_name(mr_pc_last_v2());", BRIDGE_C)
        self.assertEqual(v["v2_legacy_name"], "partial_gain")
        self.assertIn("MR_PC_OUTCOME_PARTIAL_GAIN = 2", PRODUCT_H)
        self.assertIn("MR_PC_OUTCOME_TELEMETRY_MISSING = 7", PRODUCT_H)
        self.assertIn("int outcome;", PRODUCT_H)
        self.assertIn("char outcome_name[32];", PRODUCT_H)
        self.assertIn("int execution_outcome;", PRODUCT_H)
        self.assertIn("char execution_outcome_name[32];", PRODUCT_H)

    def test_legacy_binary_abi_old_header_caller_does_not_overflow(self):
        v = self.values
        self.assertEqual(v["abi_run_rc"], "0")
        self.assertEqual(v["abi_run_canary"], "1,1")
        self.assertEqual(v["abi_finish"], "0,0,1,1")
        self.assertTrue(v["abi_last"].startswith("1,"), v["abi_last"])
        self.assertEqual(v["abi_old_size"], v["new_old_size"])
        self.assertEqual(v["abi_old_offsets"], v["new_old_offsets"])
        self.assertGreater(int(v["new_v2_size"]), int(v["new_old_size"]))
        self.assertEqual(v["abi_old_status"], "3")
        self.assertEqual(v["abi_old_outcome"], "4")
        self.assertEqual(v["abi_old_outcome_name"], "refused")
        self.assertIn("struct mr_pc_result_v2", PRODUCT_H)
        self.assertIn("int mr_pc_run_v2", PRODUCT_H)
        self.assertIn("int mr_pc_finish_v2", PRODUCT_H)
        self.assertIn("const struct mr_pc_result_v2 *mr_pc_last_v2", PRODUCT_H)
        self.assertIn("struct mr_pc_result legacy;", PRODUCT_H)

    def test_natural_drift_cannot_trigger_software_net_gain(self):
        # New execution/JSON/GUI surfaces never use the legacy net-gain
        # outcome; the legacy C API keeps its old names only for old callers.
        self.assertNotIn("partial_gain", RESULT_H)
        self.assertNotIn("partial_gain", CLI_C)
        self.assertNotIn("partial_gain", MAIN_ZM)
        self.assertIn("MR_PC_OUTCOME_PARTIAL_GAIN = 2", PRODUCT_H)
        self.assertIn('case MR_PC_OUTCOME_PARTIAL_GAIN: return "partial_gain";', PRODUCT_C)
        self.assertIn("pc.res.anon_net_estimate_bytes = -1;", PRODUCT_C)
        self.assertIn("pc.res.total_net_estimate_bytes = -1;", PRODUCT_C)
        self.assertIn("r->anon_net_estimate_bytes = r->total_net_estimate_bytes = -1;", PRODUCT_C)
        self.assertIn('\\"anon_net_estimate_bytes\\":-1', SMART_ZM)
        self.assertIn('\\"total_net_estimate_bytes\\":-1', SMART_ZM)
        self.assertIn("return 0;", RESULT_H)
        self.assertIn("mr_ra_causal_attribution_possible", RESULT_H)
        self.assertNotIn("net estimate", MAIN_ZM.lower())
        self.assertNotIn("净收益", MAIN_ZM)
        self.assertNotIn("净释放", MAIN_ZM)
        self.assertNotIn("net_observed", MAIN_ZM)

    def test_result_model_json_and_gui_keep_three_layers(self):
        self.assertIn("execution_outcome", PRODUCT_H)
        self.assertIn("scope_observation_valid", PRODUCT_H)
        self.assertIn("host_observation_valid", PRODUCT_H)
        self.assertIn("zram_device_count", PRODUCT_H)
        self.assertIn("deprecated_fields", CLI_C)
        self.assertIn('\\"schema\\": 2', CLI_C)
        for key in ("execution_outcome_name", "scope_observation_valid",
                    "scope_file_delta_bytes", "host_observation_valid",
                    "host_mem_available_delta", "host_swap_cached_delta",
                    "host_settled_30s_delta", "host_counter_window",
                    "host_counter_samples", "causal_attribution_possible",
                    "zram_device_count", "zram_devices"):
            self.assertIn(key, CLI_C)
        self.assertIn('\\"format\\": \\"memreduct-cli-last-clean\\"', CLI_C)
        self.assertIn('\\"format\\":\\"memreduct-cli-result\\"', CLI_C)
        for key in ("smart_execution_outcome", "smart_scope_observation_valid",
                    "smart_host_observation_valid",
                    "smart_host_counter_window", "smart_host_counter_samples",
                    "smart_pre_snapshot_phase",
                    "smart_causal_attribution_possible",
                    "smart_zram_device_count", "smart_zram_devices_text"):
            self.assertIn(key, MAIN_ZM)
        for phrase in ("Execution facts", "Scope observation", "Host observation",
                       "ZRAM devices", "Data validity", "Causal attribution",
                       "执行事实", "目标范围观测", "整机观测", "数据有效性"):
            self.assertIn(phrase, MAIN_ZM)
        self.assertIn("deprecated_fields", SMART_ZM)
        self.assertIn("execution_outcome_name", SMART_ZM)
        self.assertIn("host_swap_in_pages", SMART_ZM)
        self.assertIn("host_swap_out_pages", SMART_ZM)
        self.assertIn("host_counter_window", SMART_ZM)
        self.assertIn("host_counter_samples", SMART_ZM)
        self.assertIn("pre_snapshot_phase", SMART_ZM)
        self.assertIn('\\"format\\":\\"memreduct-gui-smart-clean\\"', SMART_ZM)
        self.assertIn("zram_devices", SMART_ZM)
        # Shared schema-2 keys use one spelling in both writers.
        for key in ("execution_outcome_name", "execution_outcome_code",
                    "host_swap_in_pages", "host_swap_out_pages",
                    "host_counter_window", "host_counter_samples",
                    "deprecated_fields"):
            self.assertIn(key, CLI_C)
            self.assertIn(key, SMART_ZM)
        self.assertNotIn('\\"outcome\\"', CLI_C)
        self.assertNotIn('\\"outcome_name\\":', SMART_ZM.split("pub fn telemetry_json(")[1].split("fn json_num(")[0])


if __name__ == "__main__":
    unittest.main()
