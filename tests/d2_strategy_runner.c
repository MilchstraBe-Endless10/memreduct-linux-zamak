/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * D2 strategy runner: executes the shipped reclaim backends against one
 * scope, for the comparable A/B experiment. This is a thin driver, not a
 * reimplementation: strategy A calls mr_bal_reclaim_run() (the file-first
 * backend as reviewed), strategy B calls mr_bal_reclaim_run_adaptive() (the
 * pressure-adaptive extension). Both go through the same capability gate and
 * the same swappiness=0 seam as production.
 *
 * Usage:
 *   d2_strategy_runner <scope-dir> a <budget> <batch> <max-batches>
 *   d2_strategy_runner <scope-dir> b <budget> <batch-start> <batch-min>
 *                      <max-batches> <psi-stop> <psi-rise>
 *                      <refault-limit-pages> <min-yield>
 *
 * Prints key=value lines (same names as the harnesses) plus the scoped file
 * charge before/after and the workingset_refault_file delta observed by the
 * runner itself.
 *
 * D2-B (issue #33): after the run, one machine-readable line
 *   PSI_TELEMETRY_JSON {"stop_reason":..., ..., "psi_log":[...]}
 * carries the additive telemetry fields and every PSI decision the run
 * recorded (source/value/threshold/batch/decision), so the python
 * experiment drivers can capture the stop attribution verbatim without
 * parsing the human-readable lines. The prefix is fixed and the line is a
 * single line of JSON; all string values come from the backend's own
 * closed vocabularies and are escaped defensively anyway.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "balance_reclaim.h"

/* Same minimal stat reader the backend uses, for the runner's own
 * before/after observations (read-only, relative to the scope fd). Returns
 * (uint64)-1 when the read fails, so a missing key can never pollute a
 * delta with a fake 0. */
static uint64_t read_stat_key(int scope_fd, const char *key, int bytes_scale)
{
    int fd = openat(scope_fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return (uint64_t)-1;
    char text[16384];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return (uint64_t)-1;
    text[got] = '\0';
    size_t key_length = strlen(key);
    for (char *line = text; *line != '\0';) {
        char *line_end = strchr(line, '\n');
        if (line_end == NULL) line_end = line + strlen(line);
        if ((size_t)(line_end - line) > key_length &&
            strncmp(line, key, key_length) == 0 && line[key_length] == ' ') {
            uint64_t value = 0;
            int digits = 0;
            for (char *p = line + key_length + 1; *p >= '0' && *p <= '9'; p++) {
                value = value * 10u + (uint64_t)(*p - '0');
                digits++;
            }
            if (digits > 0) return bytes_scale ? value : value * 4096ull;
            return (uint64_t)-1;
        }
        if (*line_end == '\0') break;
        line = line_end + 1;
    }
    return (uint64_t)-1;
}

#define MIB (1024ull * 1024ull)

#define PSI_TELEMETRY_PREFIX "PSI_TELEMETRY_JSON "

/* One JSON string literal with the minimal escaping. Values come from the
 * backend's closed vocabularies (mr_bal_*_name, psi log source/decision),
 * but the runner does not trust that: anything outside the printable safe
 * set is escaped or hex-escaped so the line stays parseable. */
static void json_string(const char *text)
{
    if (text == NULL) text = "not_observed";
    putchar('"');
    for (; *text != '\0'; text++) {
        unsigned char c = (unsigned char)*text;
        if (c == '"' || c == '\\') {
            putchar('\\');
            putchar((int)c);
        } else if (c < 0x20u) {
            printf("\\u%04x", (unsigned)c);
        } else {
            putchar((int)c);
        }
    }
    putchar('"');
}

/* The structured telemetry line: additive run-result fields plus the PSI
 * decision log ring as it stands after the run. -1 means "not observed";
 * that is a real answer, never folded into 0. */
static void print_psi_telemetry(const struct mr_bal_run_result *result)
{
    printf(PSI_TELEMETRY_PREFIX);
    printf("{\"stop_reason\":");
    json_string(mr_bal_stop_name(result->stop_reason));
    printf(",\"status\":");
    json_string(mr_bal_run_status_name(result->status));
    printf(",\"batches_attempted\":%u", result->batches_attempted);
    printf(",\"batches_accepted\":%u", result->batches_accepted);
    printf(",\"global_psi_last_centi\":%lld",
           (long long)result->global_psi_last_centi);
    printf(",\"local_psi_round_start_centi\":%lld",
           (long long)result->local_psi_round_start_centi);
    printf(",\"local_psi_last_centi\":%lld",
           (long long)result->local_psi_last_centi);
    printf(",\"local_psi_available\":%lld",
           (long long)result->local_psi_available);
    printf(",\"psi_log\":[");
    long count = mr_bal_psi_log_count();
    for (long i = 0; i < count; i++) {
        if (i > 0) printf(",");
        printf("{\"source\":");
        json_string(mr_bal_psi_log_source(i));
        printf(",\"value\":%lld", mr_bal_psi_log_value(i));
        printf(",\"threshold\":%lld", mr_bal_psi_log_threshold(i));
        printf(",\"batch\":%ld", mr_bal_psi_log_batch(i));
        printf(",\"decision\":");
        json_string(mr_bal_psi_log_decision(i));
        printf("}");
    }
    printf("]}\n");
}

int main(int argc, char **argv)
{
    if (argc < 5) {
        fprintf(stderr, "usage: %s <scope> a <budget> <batch> <max>\n"
               "       %s <scope> b <budget> <start> <min> <max> <psi-stop>"
               " <psi-rise> <refault-pages> <min-yield> [probe-bytes]\n",
               argv[0], argv[0]);
        return 2;
    }
    int fd = open(argv[1], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) { perror("open scope"); return 1; }

    uint64_t file_before = read_stat_key(fd, "file", 1);
    uint64_t refault_before = read_stat_key(fd, "workingset_refault_file", 0);
    uint64_t t0 = mr_bal_reclaim_mono_ms();

    struct mr_bal_run_result result;
    int rc;
    if (strcmp(argv[2], "a") == 0) {
        if (argc != 6) { fprintf(stderr, "strategy a needs 5 args\n"); return 2; }
        struct mr_bal_run_config cfg;
        mr_bal_run_config_for_budget(strtoull(argv[3], NULL, 10), &cfg);
        cfg.batch_bytes = strtoull(argv[4], NULL, 10);
        cfg.max_batches = (uint32_t)strtoul(argv[5], NULL, 10);
        cfg.psi_stop_centi = 0; /* strategy A as shipped: no PSI guard here */
        rc = mr_bal_reclaim_run(fd, &cfg, &result);
    } else if (strcmp(argv[2], "b") == 0) {
        /* R8: an OPTIONAL 11th argument appends probe_bytes (dynamic-start
         * probe size, 0 = batch_min = the pre-R8 behaviour). The existing
         * 10-argument contract is untouched — the C-line experiment
         * scripts keep their exact argv. */
        if (argc != 11 && argc != 12) {
            fprintf(stderr, "strategy b needs 10 args (+optional probe-bytes)\n");
            return 2;
        }
        struct mr_bal_adaptive_config cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.budget_bytes = strtoull(argv[3], NULL, 10);
        cfg.batch_start_bytes = strtoull(argv[4], NULL, 10);
        cfg.batch_min_bytes = strtoull(argv[5], NULL, 10);
        cfg.max_batches = (uint32_t)strtoul(argv[6], NULL, 10);
        cfg.psi_stop_centi = (uint32_t)strtoul(argv[7], NULL, 10);
        cfg.psi_rise_centi = (uint32_t)strtoul(argv[8], NULL, 10);
        cfg.refault_limit_bytes = strtoull(argv[9], NULL, 10) * 4096ull;
        cfg.min_yield_centi = (uint32_t)strtoul(argv[10], NULL, 10);
        if (argc == 12) cfg.probe_bytes = strtoull(argv[11], NULL, 10);
        rc = mr_bal_reclaim_run_adaptive(fd, &cfg, &result);
    } else {
        fprintf(stderr, "strategy must be a or b\n");
        return 2;
    }
    if (rc != 0) return 1;

    /* Runner's own observations, while the scope fd is still open. */
    uint64_t t1 = mr_bal_reclaim_mono_ms();
    uint64_t file_after = read_stat_key(fd, "file", 1);
    uint64_t refault_after = read_stat_key(fd, "workingset_refault_file", 0);
    close(fd);

    printf("status=%s\n", mr_bal_run_status_name(result.status));
    printf("caps=%s\n", mr_bal_caps_name(result.caps));
    printf("stop=%s\n", mr_bal_stop_name(result.stop_reason));
    printf("requested=%llu\n", (unsigned long long)result.requested_bytes);
    printf("accepted=%llu\n", (unsigned long long)result.accepted_bytes);
    /* A5 (R8) additive mirror of the r7_runner contract: the EAGAIN
     * three-state's observed file+anon delta, -1 when unverifiable. */
    printf("eagain_delta_bytes=%lld\n",
           (long long)result.eagain_observed_delta_bytes);
    printf("attempted=%u\n", result.batches_attempted);
    printf("accepted_batches=%u\n", result.batches_accepted);
    printf("rejected_batches=%u\n", result.batches_rejected);
    printf("error_code=%d\n", (int)result.error_code);
    printf("stopped_early=%d\n", (int)result.stopped_early);
    printf("duration_ms=%llu\n", (unsigned long long)(t1 - t0));
    /* R8 (additive, stated runner contract): the scoped file+anon charge
     * drop across the rejected (EAGAIN) batch window, in bytes;
     * -1 = unverifiable. Same field and shape r7_runner.c already prints
     * (eagain_delta_bytes there, eagain_observed_delta_bytes here). */
    printf("eagain_observed_delta_bytes=%lld\n",
           (long long)result.eagain_observed_delta_bytes);
    printf("file_before=%llu\n", (unsigned long long)file_before);
    printf("file_before_readable=%d\n", file_before != (uint64_t)-1);
    printf("file_after_runner=%llu\n", (unsigned long long)file_after);
    printf("file_after_readable=%d\n", file_after != (uint64_t)-1);
    printf("refault_before_runner=%llu\n", (unsigned long long)refault_before);
    printf("refault_before_readable=%d\n",
           refault_before != (uint64_t)-1);
    printf("refault_after_runner=%llu\n", (unsigned long long)refault_after);
    printf("refault_after_readable=%d\n", refault_after != (uint64_t)-1);
    if (file_before != (uint64_t)-1 && file_after != (uint64_t)-1) {
        printf("file_moved_runner=%lld\n",
               (long long)(file_before - file_after));
    } else {
        printf("file_moved_runner=unreadable\n");
    }
    if (refault_before != (uint64_t)-1 && refault_after != (uint64_t)-1) {
        printf("refault_delta_runner=%lld\n",
               (long long)(refault_after - refault_before));
    } else {
        printf("refault_delta_runner=unreadable\n");
    }
    /* R8 (additive): the probe's measured acceptance and every write the
     * seam saw, as the requested byte count parsed from the write text
     * itself. The capability probe's "0" request is included first so
     * callers can skip it; this is how the A1 calibration observes the
     * probe batch and the amplification (first real batch) that
     * followed it. */
    printf("probe_accept_centi=%lld\n",
           (long long)result.probe_accept_centi);
    printf("writes=");
    {
        long count = mr_bal_write_log_count();
        long start = count > 64 ? count - 64 : 0;
        for (long i = start; i < count; i++) {
            const char *text = mr_bal_write_log_text(i);
            unsigned long long bytes = 0;
            if (sscanf(text, "%llu", &bytes) == 1) {
                printf("%s%llu", i > start ? "," : "", bytes);
            }
        }
        printf("\n");
    }
    print_psi_telemetry(&result);
    return 0;
}
