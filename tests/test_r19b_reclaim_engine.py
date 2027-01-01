"""R19-B file-first reclaim scoring, batch guards and telemetry tests.

The decision rules live in native/reclaim_score.h and are driven here with
deterministic fixtures.  Source assertions bind the product engine, bridge,
CLI and GUI telemetry to those rules without touching host /proc or cgroups.
"""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"
PRODUCT_C = (NATIVE / "product_clean.c").read_text()
PRODUCT_H = (NATIVE / "product_clean.h").read_text()
SCORE_H = (NATIVE / "reclaim_score.h").read_text()
RESULT_H = (NATIVE / "result_attribution.h").read_text()
BRIDGE_C = (NATIVE / "balance_bridge.c").read_text()
BRIDGE_H = (NATIVE / "balance_bridge.h").read_text()
CLI_C = (NATIVE / "memreduct_cli.c").read_text()
SMART_ZM = (ROOT / "src" / "smart_clean_ui.zm").read_text()
MAIN_ZM = (ROOT / "src" / "main.zm").read_text()

MIB = 1024 * 1024

HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include "reclaim_score.h"

static void print_score(const char *name, const struct mr_rs_config *cfg,
                        const struct mr_rs_scope_input *in)
{
    struct mr_rs_scope_score s;
    int rc = mr_rs_scope_score(cfg, in, &s);
    printf("%s=%d,%d,%lld,%s\n", name, rc, s.eligible,
           (long long)s.score, mr_rs_reason_name(s.reason));
}

int main(void)
{
    struct mr_rs_config cfg;
    mr_rs_config_default(&cfg);
    struct mr_rs_scope_input in;
    memset(&in, 0, sizeof in);
    in.inactive_file = 64LL * 1024 * 1024;
    in.active_file = 8LL * 1024 * 1024;
    in.file_bytes = 96LL * 1024 * 1024;
    in.file_dirty = 1LL * 1024 * 1024;
    in.file_writeback = 0;
    in.refault_delta_pages = 0;
    in.refault_window_ms = 200;
    in.page_size = 4096;
    in.local_psi = 100;
    print_score("score_ok", &cfg, &in);

    struct mr_rs_scope_input t = in;
    t.inactive_file = 16LL * 1024 * 1024;
    t.active_file = 256LL * 1024 * 1024;
    print_score("score_active_dominated", &cfg, &t);

    t = in;
    t.file_dirty = 16LL * 1024 * 1024;
    print_score("score_dirty_high", &cfg, &t);

    t = in;
    t.file_writeback = 16LL * 1024 * 1024;
    print_score("score_writeback_high", &cfg, &t);

    t = in;
    t.refault_delta_pages = 4096;
    print_score("score_refault_high", &cfg, &t);

    t = in;
    t.local_psi = 2000;
    print_score("score_psi_high", &cfg, &t);

    t = in;
    t.file_dirty = -1;
    print_score("score_telemetry_missing", &cfg, &t);

    t = in;
    t.active_file = -1;
    print_score("score_active_missing", &cfg, &t);

    t = in;
    t.refault_delta_pages = -1;
    print_score("score_refault_unknown_reset", &cfg, &t);

    t = in;
    t.refault_window_ms = 0;
    print_score("score_refault_unknown_window", &cfg, &t);

    t = in;
    t.page_size = 0;
    print_score("score_refault_unknown_page_size", &cfg, &t);

    t = in;
    t.active_file = 0;
    print_score("score_no_active", &cfg, &t);
    t.active_file = 64LL * 1024 * 1024;
    t.inactive_file = 64LL * 1024 * 1024;
    print_score("score_high_active", &cfg, &t);

    t = in;
    t.refault_delta_pages = 0;
    print_score("score_no_refault", &cfg, &t);
    t.refault_delta_pages = 8;
    print_score("score_some_refault", &cfg, &t);
    t = in;
    t.file_bytes = 1024LL * 1024 * 1024;
    t.refault_delta_pages = 32;
    print_score("score_abs_rate_high", &cfg, &t);

    printf("recent_boundary=%d,%d,%d\n",
           mr_rs_recent_refault_high(&cfg, 16, 4096, 250,
                                     1024LL * 1024 * 1024),
           mr_rs_recent_refault_high(&cfg, 17, 4096, 250,
                                     1024LL * 1024 * 1024),
           mr_rs_recent_refault_high(&cfg, 16, 4096, 251,
                                     1024LL * 1024 * 1024));

    t = in;
    t.local_psi = 0;
    print_score("score_no_psi", &cfg, &t);
    t.local_psi = 1000;
    print_score("score_penalty_psi", &cfg, &t);

    printf("cap_grow=%lld\n",
           (long long)mr_rs_next_batch_cap(16LL * 1024 * 1024,
                                           16LL * 1024 * 1024,
                                           16LL * 1024 * 1024,
                                           12LL * 1024 * 1024,
                                           8LL * 1024 * 1024,
                                           32LL * 1024 * 1024));
    printf("cap_shrink=%lld\n",
           (long long)mr_rs_next_batch_cap(16LL * 1024 * 1024,
                                           16LL * 1024 * 1024,
                                           8LL * 1024 * 1024,
                                           0,
                                           8LL * 1024 * 1024,
                                           32LL * 1024 * 1024));
    printf("cap_hold=%lld\n",
           (long long)mr_rs_next_batch_cap(16LL * 1024 * 1024,
                                           16LL * 1024 * 1024,
                                           16LL * 1024 * 1024,
                                           6LL * 1024 * 1024,
                                           8LL * 1024 * 1024,
                                           32LL * 1024 * 1024));

    int streak = 0;
    int stop1 = mr_rs_no_progress_step(streak, 0, &streak);
    int stop2 = mr_rs_no_progress_step(streak, 0, &streak);
    printf("no_progress=%d,%d,%d\n", stop1, stop2, streak);
    streak = 0;
    int reset = mr_rs_no_progress_step(1, 4096, &streak);
    printf("no_progress_reset=%d,%d\n", reset, streak);

    printf("ratio_equal=%lld\n",
           (long long)mr_rs_ratio_centi(INT64_MAX, INT64_MAX));
    printf("ratio_huge=%lld\n",
           (long long)mr_rs_ratio_centi(INT64_MAX - 1, INT64_MAX));
    printf("ratio_half=%lld\n",
           (long long)mr_rs_ratio_centi(INT64_MAX / 2, INT64_MAX));
    printf("ratio_small=%lld\n", (long long)mr_rs_ratio_centi(1, 2));
    printf("refault_ratio_huge=%lld\n",
           (long long)mr_rs_refault_ratio_centi(INT64_MAX, 4096, 200,
                                                 128LL * 1024 * 1024));
    printf("refault_rate_huge=%lld\n",
           (long long)mr_rs_refault_rate_bytes(INT64_MAX, 4096, 200));

    struct mr_rs_guard_input gi;
    memset(&gi, 0, sizeof gi);
    gi.psi_before_centi = 100;
    gi.psi_after_centi = 100;
    gi.accepted_bytes = 16LL * 1024 * 1024;
    gi.page_size = 4096;
    gi.swap_in_pages = 1;
    gi.swap_out_pages = 1;
    gi.refault_file_pages = 1;
    gi.no_progress_streak = 0;
    struct mr_rs_guard_result gr;
    int grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_none=%d,%s\n", grc, mr_rs_guard_name(gr.stop));

    gi.psi_after_centi = 3000;
    grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_pressure=%d,%s\n", grc, mr_rs_guard_name(gr.stop));

    gi.psi_after_centi = 100;
    gi.swap_out_pages = 20000;
    grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_swap_io=%d,%s\n", grc, mr_rs_guard_name(gr.stop));

    gi.swap_out_pages = 1;
    gi.refault_file_pages = 9000;
    grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_refault=%d,%s\n", grc, mr_rs_guard_name(gr.stop));

    gi.refault_file_pages = 1;
    gi.no_progress_streak = 2;
    grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_no_progress=%d,%s\n", grc, mr_rs_guard_name(gr.stop));

    gi.psi_before_centi = -1;
    gi.psi_after_centi = -1;
    gi.swap_in_pages = -1;
    gi.swap_out_pages = -1;
    gi.refault_file_pages = -1;
    gi.no_progress_streak = 0;
    grc = mr_rs_guard_eval(&gi, &gr);
    printf("guard_unknown=%d,%s\n", grc, mr_rs_guard_name(gr.stop));
    return 0;
}
'''


PRODUCT_HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include "product_clean.h"

int main(void)
{
    struct mr_pc_config cfg;
    mr_pc_config_default(&cfg);
    cfg.mode = MR_PC_QUICK;
    cfg.max_request_bytes = 1;
    struct mr_pc_result_v2 r;
    memset(&r, 0, sizeof r);
    int rc = mr_pc_run_v2(&cfg, &r);
    char batches[4096];
    int brc = mr_pc_batches_json(batches, sizeof batches);
    char cands[65536];
    int crc = mr_pc_candidates_json(cands, sizeof cands);
    size_t clen = strlen(cands);
    int cand_shape = clen >= 2 && cands[0] == '[' && cands[clen - 1] == ']';
    struct mr_pc_batch_record rec;
    int get_bad = mr_pc_batch_get(0, &rec);
    printf("prod_rc=%d\n", rc);
    printf("prod_batches=%d,%d,%s\n", mr_pc_batch_count(), brc, batches);
    printf("prod_candidates=%d,%d,%d\n", mr_pc_candidate_count(), crc, cand_shape);
    printf("prod_get_bad=%d\n", get_bad);
    printf("prod_reason=%s\n", mr_pc_candidate_reason());
    printf("prod_kernel=%s\n", mr_pc_kernel_release());
    printf("prod_cgroup=%d\n", mr_pc_cgroup_v2_capable());
    return 0;
}
"""

class R19BReclaimEngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="r19b-score-")
        root = pathlib.Path(cls._tmp.name)
        src = root / "score_harness.c"
        src.write_text(HARNESS)
        binary = root / "score_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(src), "-o", str(binary)],
            check=True, capture_output=True, text=True,
        )
        out = subprocess.run([str(binary)], check=True,
                             capture_output=True, text=True).stdout
        cls.values = {}
        for line in out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value

        psrc = root / "product_harness.c"
        psrc.write_text(PRODUCT_HARNESS)
        pbin = root / "product_harness"
        subprocess.run(
            ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-pedantic", "-I", str(NATIVE), str(psrc),
             str(NATIVE / "product_clean.c"),
             str(NATIVE / "balance_exec.c"),
             str(NATIVE / "anon_reclaim.c"),
             str(NATIVE / "balance_reclaim.c"),
             str(NATIVE / "balance_policy.c"),
             "-o", str(pbin)],
            check=True, capture_output=True, text=True,
        )
        pout = subprocess.run([str(pbin)], check=True,
                              capture_output=True, text=True).stdout
        for line in pout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.values[key] = value

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_candidate_scoring_skips_risky_and_unknown_scopes(self):
        v = self.values
        self.assertTrue(v["score_ok"].startswith("1,1,"), v["score_ok"])
        self.assertTrue(v["score_ok"].endswith(",ok"), v["score_ok"])
        self.assertTrue(v["score_active_dominated"].startswith("0,0,"))
        self.assertTrue(v["score_active_dominated"].endswith(",active_dominated"))
        self.assertTrue(v["score_dirty_high"].startswith("0,0,"))
        self.assertTrue(v["score_dirty_high"].endswith(",dirty_high"))
        self.assertTrue(v["score_writeback_high"].startswith("0,0,"))
        self.assertTrue(v["score_writeback_high"].endswith(",writeback_high"))
        self.assertTrue(v["score_refault_high"].startswith("0,0,"))
        self.assertTrue(v["score_refault_high"].endswith(",refault_high"))
        self.assertTrue(v["score_abs_rate_high"].startswith("0,0,"))
        self.assertTrue(v["score_abs_rate_high"].endswith(",refault_high"))
        self.assertTrue(v["score_psi_high"].startswith("0,0,"))
        self.assertTrue(v["score_psi_high"].endswith(",local_psi_high"))
        self.assertTrue(v["score_telemetry_missing"].startswith("0,0,"))
        self.assertTrue(v["score_telemetry_missing"].endswith(",telemetry_missing"))
        self.assertTrue(v["score_active_missing"].startswith("0,0,"))
        self.assertTrue(v["score_active_missing"].endswith(",telemetry_missing"))
        self.assertTrue(v["score_refault_unknown_reset"].startswith("0,0,"))
        self.assertTrue(v["score_refault_unknown_reset"].endswith(",refault_unknown"))
        self.assertTrue(v["score_refault_unknown_window"].startswith("0,0,"))
        self.assertTrue(v["score_refault_unknown_window"].endswith(",refault_unknown"))
        self.assertTrue(v["score_refault_unknown_page_size"].startswith("0,0,"))
        self.assertTrue(v["score_refault_unknown_page_size"].endswith(",refault_unknown"))

    def test_recent_refault_absolute_floor_is_strictly_above_64_pages_s(self):
        self.assertEqual(self.values["recent_boundary"], "0,1,0")

    def test_scoring_discounts_active_refault_and_local_psi(self):
        v = self.values
        def score(key):
            return int(v[key].split(",")[2])
        self.assertGreater(score("score_no_active"), score("score_high_active"))
        self.assertGreater(score("score_no_refault"), score("score_some_refault"))
        self.assertGreater(score("score_no_psi"), score("score_penalty_psi"))

    def test_ratio_and_huge_refault_math_does_not_overflow(self):
        v = self.values
        self.assertEqual(v["ratio_equal"], "10000")
        self.assertEqual(v["ratio_huge"], "9999")
        self.assertEqual(v["ratio_small"], "5000")
        self.assertGreaterEqual(int(v["ratio_half"]), 4999)
        self.assertLessEqual(int(v["ratio_half"]), 5000)
        self.assertEqual(v["refault_ratio_huge"], "10000")
        self.assertGreater(int(v["refault_rate_huge"]), 0)

    def test_adaptive_batch_cap_grows_and_shrinks_with_yield(self):
        v = self.values
        self.assertEqual(v["cap_grow"], str(24 * MIB))
        self.assertEqual(v["cap_shrink"], str(8 * MIB))
        self.assertEqual(v["cap_hold"], str(16 * MIB))

    def test_no_progress_stops_after_two_zero_progress_batches(self):
        self.assertEqual(self.values["no_progress"], "0,1,2")
        self.assertEqual(self.values["no_progress_reset"], "0,0")

    def test_guard_stops_on_pressure_swap_refault_and_no_progress(self):
        v = self.values
        self.assertEqual(v["guard_none"], "0,none")
        self.assertEqual(v["guard_pressure"], "1,pressure_worse")
        self.assertEqual(v["guard_swap_io"], "1,swap_io")
        self.assertEqual(v["guard_refault"], "1,refault")
        self.assertEqual(v["guard_no_progress"], "1,no_progress")
        self.assertEqual(v["guard_unknown"], "0,none")

    def test_product_engine_uses_r19b_metrics_scoring_and_records(self):
        for needle in (
            '#include "reclaim_score.h"',
            'strcmp(key, "file_dirty")',
            'strcmp(key, "file_writeback")',
            'openat(fd, "memory.events"',
            'mr_rs_scope_score(&rcfg, &in, &sc)',
            'in.refault_delta_pages = s->refault_delta_pages;',
            'in.refault_window_ms = s->refault_window_ms;',
            'in.page_size = page_size;',
            'PC_REFAULT_WINDOW_MS',
            's->refault_delta_pages = -1;',
            'pc_scope_identity_same(s, &after)',
            'mr_ra_counter_delta(s->refault_before_pages, after.refault_file',
            'audit.refault_delta_pages = s->refault_delta_pages;',
            'audit.refault_window_ms = s->refault_window_ms;',
            'char scope[1537]',
            'mr_rs_next_batch_cap(batch_cap_before',
            'mr_rs_no_progress_step(pc.no_progress_streak',
            'mr_rs_guard_eval(&gi, &gr)',
            'gi.accepted_bytes = accepted;',
            'if (swap_out_d > (accepted / mr_pc_page_size()) * 2 + 1000) {',
            'pc_set_stop("scope_gone")',
            'pc_set_stop("scope_permission")',
            'pc_set_stop("no_progress")',
            'pc.batch_records[pc.batch_record_count++]',
            'pc.candidate_audit[pc.candidate_audit_count++]',
            'br->scope_dirty_after',
            'br->scope_local_psi_before',
            'br->scope_local_psi_after',
            'mr_pc_batches_json',
            'mr_pc_candidates_json',
            'mr_pc_candidates_text',
            'mr_ra_counter_delta(before.refault_file, after.refault_file',
            'pc_set_stop("refault")',
            'if (scope_refault_delta_pages < 0)',
            'strstr(s->rel, "dsh-")',
            'strcmp(s->rel, self_rel) == 0',
            'pc_protect_scope(s, 8)',
        ):
            self.assertIn(needle, PRODUCT_C)
        self.assertIn("MR_RS_REFAULT_UNKNOWN", SCORE_H)
        self.assertIn("refault_delta_pages", SCORE_H)
        self.assertIn("refault_window_ms", SCORE_H)
        self.assertIn("in->active_file < 0 ||", SCORE_H)
        for needle in (
            "struct mr_pc_batch_record",
            "struct mr_pc_candidate_audit",
            "mr_pc_batch_count",
            "mr_pc_batch_get",
            "mr_pc_candidate_reason",
            "mr_pc_candidate_score",
            "mr_pc_candidate_count",
            "mr_pc_candidate_get",
            "mr_pc_batches_json",
            "mr_pc_candidates_json",
            "mr_pc_candidates_text",
            "refault_delta_pages",
            "refault_window_ms",
            "mr_pc_kernel_release",
            "mr_pc_cgroup_v2_capable",
        ):
            self.assertIn(needle, PRODUCT_H)

    def test_scope_gone_and_permission_are_execution_errors(self):
        block = RESULT_H.split("static inline int mr_ra_stop_is_error")[1].split("}", 1)[0]
        self.assertIn('strcmp(stop, "scope_gone")', block)
        self.assertIn('strcmp(stop, "scope_permission")', block)
        self.assertNotIn('strcmp(stop, "no_progress")', block)

    def test_bridge_cli_and_gui_expose_batch_and_candidate_telemetry(self):
        for needle in (
            "mr_bal_bridge_product_batch_count",
            "mr_bal_bridge_product_batch_records_json",
            "mr_bal_bridge_product_candidate_reason",
            "mr_bal_bridge_product_candidate_score",
            "mr_bal_bridge_product_candidate_count",
            "mr_bal_bridge_product_candidate_audit_json",
            "mr_bal_bridge_product_candidate_audit_text",
            "mr_bal_bridge_product_kernel_release",
            "mr_bal_bridge_product_cgroup_v2_capable",
        ):
            self.assertIn(needle, BRIDGE_H)
            self.assertIn(needle, BRIDGE_C)
        self.assertIn("static char buf[MR_PC_JSON_CAP];", BRIDGE_C)
        self.assertIn('return "null";', BRIDGE_C)
        self.assertNotIn("char buf[65536]", BRIDGE_C)
        for needle in ("batch_count", "batch_records", "candidate_count",
                       "candidate_audit", "kernel_release",
                       "cgroup_v2_capable"):
            self.assertIn(needle, CLI_C)
            self.assertIn(needle, SMART_ZM)
        self.assertIn("static char batch_json[MR_PC_JSON_CAP];", CLI_C)
        self.assertIn("static char cand_json[MR_PC_JSON_CAP];", CLI_C)
        self.assertIn("mr_pc_candidates_text", CLI_C)
        self.assertIn("candidate audit: ", CLI_C)
        self.assertIn('snprintf(batch_json, sizeof batch_json, "null");', CLI_C)
        self.assertNotIn("char batch_json[65536]", CLI_C)
        for needle in (
            "smart_batch_record_count",
            "smart_batch_records_json",
            "smart_candidate_reason",
            "smart_candidate_score",
            "smart_candidate_count",
            "smart_candidate_audit_json",
            "smart_candidate_audit_text",
            "mr_bal_bridge_product_candidate_audit_text",
            "Candidate audit: ",
            "候选审计：",
            "smart_kernel_release",
            "smart_cgroup_v2_capable",
            "Batch progress: ",
            "批次进展：",
        ):
            self.assertIn(needle, MAIN_ZM)
        self.assertIn("mr_pc_batch_count", BRIDGE_C)
        self.assertIn("mr_pc_candidates_json", BRIDGE_C)
        for name in ("no_progress", "scope_gone", "scope_permission",
                     "scope_open_failed"):
            self.assertIn(f'if name == "{name}"', SMART_ZM)

    def test_json_buffers_cover_worst_case_transcript(self):
        self.assertIn("#define MR_PC_JSON_CAP (1024u * 1024u)", PRODUCT_H)
        cap = 1024 * 1024
        batch_worst = 64 * (1536 + 768 + 384 + 384 + 4096)
        cand_worst = 64 * (1536 + 768 + 192 + 2048)
        self.assertGreaterEqual(cap, batch_worst)
        self.assertGreaterEqual(cap, cand_worst)
        self.assertIn("char scope[1537], label[769], reason[385], stop[385];",
                      PRODUCT_C)
        self.assertIn("char scope[1537], label[769], reason[193];", PRODUCT_C)
        for key in ("refault_before_pages", "refault_after_pages",
                    "refault_delta_pages", "refault_window_ms",
                    "refault_rate_bytes_per_s", "refault_ratio_centi"):
            self.assertIn(key, PRODUCT_C)

    def test_cli_report_reader_is_not_limited_to_64k(self):
        self.assertIn("static int read_file_all", CLI_C)
        self.assertIn("read_file_all(path, &text)", CLI_C)
        self.assertNotIn("char text[65536]", CLI_C)
        with tempfile.TemporaryDirectory(prefix="r19b-cli-report-") as tmp:
            root = pathlib.Path(tmp)
            cli = root / "memreduct-cli"
            subprocess.run(
                ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                 "-pedantic", "-I", str(NATIVE),
                 str(NATIVE / "memreduct_cli.c"),
                 str(NATIVE / "product_clean.c"),
                 str(NATIVE / "balance_exec.c"),
                 str(NATIVE / "anon_reclaim.c"),
                 str(NATIVE / "balance_reclaim.c"),
                 str(NATIVE / "balance_policy.c"),
                 "-o", str(cli)],
                check=True, capture_output=True, text=True,
            )
            state = root / "state" / "memreduct"
            state.mkdir(parents=True)
            payload = json.dumps({
                "schema": 2,
                "format": "memreduct-cli-last-clean",
                "batch_records": [
                    {"i": i, "pad": "x" * 200} for i in range(400)
                ],
            })
            self.assertGreater(len(payload), 65536)
            report = state / "last-clean.json"
            report.write_text(payload)
            env = os.environ.copy()
            env.update({
                "XDG_STATE_HOME": str(root / "state"),
                "HOME": str(root / "home"),
            })
            ran = subprocess.run([str(cli), "--report"], env=env,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertEqual(ran.stdout, payload)
            self.assertEqual(json.loads(ran.stdout)["batch_records"][-1]["i"], 399)

    def test_product_json_transcript_is_valid_and_empty_without_batches(self):
        v = self.values
        self.assertEqual(v["prod_rc"], "0")
        self.assertEqual(v["prod_batches"], "0,0,[]")
        self.assertEqual(v["prod_candidates"].split(",")[1], "0")
        self.assertEqual(v["prod_candidates"].split(",")[2], "1")
        self.assertTrue(v["prod_kernel"], "kernel release must be recorded")
        self.assertIn(v["prod_cgroup"], ("-1", "0", "1"))
        self.assertEqual(v["prod_get_bad"], "-1")
        self.assertIn("prod_reason", v)

    def test_scoring_header_is_pure_no_io_no_clock(self):
        code = "\n".join(line for line in SCORE_H.splitlines()
                         if not line.strip().startswith("*") and
                         not line.strip().startswith("/*"))
        for banned in ("open(", "fopen(", "read(", "write(", "clock_",
                       "time(", "/proc/", "/sys/"):
            self.assertNotIn(banned, code)


if __name__ == "__main__":
    unittest.main()
