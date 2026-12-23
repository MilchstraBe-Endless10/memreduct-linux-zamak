/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R7 runner: drives mr_bal_reclaim_run_adaptive() against a fixture scope
 * with the R7 cost guards and the dynamic batch start, for
 * tests/test_r7_exec_guards.py. A separate file ON PURPOSE: the R7 knobs
 * (zram/swap limits, dynamic batch_start) extend the adaptive config, and
 * d2_strategy_runner.c's argv contract must not move — the C-line
 * experiment scripts depend on it verbatim.
 *
 * Same fixture philosophy as d2_adaptive_harness.c: the "kernel" is the
 * write seam (mr_bal_set_write_hook) updating the fixture memory.stat /
 * memory.current, PSI is a scripted reader, and the R7 cost sources
 * (zram mm_stat, /proc/vmstat swap counters) are scripted readers
 * installed through the mr_bal_test_set_zram_reader /
 * mr_bal_test_set_swap_reader seams. No real cgroup, no real /sys, no
 * real vmstat, no privileged call anywhere.
 *
 * Usage:
 *   r7_runner <scope-dir> <spec;spec;...> <psi-list> <budget>
 *             <batch-start> <batch-min> <max-batches> <psi-stop>
 *             <psi-rise> <refault-limit-pages> <min-yield>
 *             <zram-limit> <swap-limit> <zram-list> <swap-list>
 *
 * spec:  accept:<moved_pages>:<refault_pages> | eagain | eagain:<moved_pages>
 *        (one per batch; eagain:<pages> refuses with EAGAIN but still drops
 *        the fixture's file charge by <pages> — the measured "EAGAIN can
 *        still have moved something" reality)
 * psi-list:   comma-separated centi values in GLOBAL read order, last
 *             repeats; "none" = no override (real /proc reader).
 * [probe-bytes]: OPTIONAL R8 argv[16], the dynamic-start probe size
 *             (0 = batch_min, the pre-R8 behaviour).
 * [local-psi-list]: OPTIONAL R8 argv[17], centi values in LOCAL read
 *             order (round-start baseline, then one after each batch),
 *             last repeats; "none" = no override (real file reader);
 *             "unavailable" = every read fails.
 * zram-list:  comma-separated compr byte values in READ order, last
 *             repeats; "unavailable" = every read fails.
 * swap-list:  comma-separated "<pswpin>:<pswpout>" cumulative page pairs
 *             in READ order, last repeats; "unavailable" = every read
 *             fails.
 *
 * Prints key=value lines; "writes=" lists every write the seam saw, in
 * order, as the requested byte count (probe included) — that is how the
 * dynamic batch_start derivation is observed.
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

#define MAX_STEPS 64
#define PAGE 4096LL

static struct {
    int accept;          /* 1 accept, 0 refuse (EAGAIN) */
    long long moved_pages;      /* applied on accept, or on eagain:drop */
    long long refault_pages;
    int unlink_stat;     /* 1 = refuse AND remove the fixture stat files */
} g_specs[MAX_STEPS];
static int g_spec_count;
static int g_batch_index;

static long long g_psi[MAX_STEPS * 2 + 4];
static int g_psi_count;
static int g_psi_index;
static int g_psi_armed;

static long long g_zram[MAX_STEPS * 2 + 4];
static int g_zram_count;
static int g_zram_index;
static int g_zram_armed;

static long long g_swap_in[MAX_STEPS * 2 + 4];
static long long g_swap_out[MAX_STEPS * 2 + 4];
static int g_swap_count;
static int g_swap_index;
static int g_swap_armed;

/* R8: scripted cgroup-LOCAL PSI (memory.pressure some avg10), read in
 * the executor's order: round-start baseline first (when psi-rise is
 * armed), then one read after every batch. Same list semantics as the
 * global list; a value < 0 in the list (token "none") makes that read
 * FAIL, which is how the fail-closed paths are reached. */
static long long g_local_psi[MAX_STEPS * 2 + 4];
static int g_local_psi_count;
static int g_local_psi_index;
static int g_local_psi_armed;

static char g_stat_path[512];
static char g_current_path[512];
static long long g_stat_anon;
static long long g_stat_file;
static long long g_stat_refault;
static long long g_current;
static int g_omit_refault_key; /* argv[18]: fixture without the refault key */

static void fixture_write(void)
{
    FILE *fp = fopen(g_stat_path, "w");
    if (fp != NULL) {
        fprintf(fp, "anon %lld\n", g_stat_anon);
        fprintf(fp, "file %lld\n", g_stat_file);
        if (!g_omit_refault_key)
            fprintf(fp, "workingset_refault_file %lld\n", g_stat_refault);
        (void)fclose(fp);
    }
    fp = fopen(g_current_path, "w");
    if (fp != NULL) {
        fprintf(fp, "%lld\n", g_current);
        (void)fclose(fp);
    }
}

static long hook(int fd, const char *text, unsigned long length)
{
    (void)fd;
    if (strncmp(text, "0 ", 2) == 0)
        return (long)length; /* the zero-byte capability probe: a no-op */
    if (g_batch_index >= g_spec_count)
        g_batch_index = g_spec_count - 1; /* last spec repeats, loudly */
    int i = g_batch_index++;
    if (!g_specs[i].accept) {
        /* "eagain:<pages>": the request is refused (EAGAIN, never
         * retried) but the scope's charge still drops — the measured
         * reality that EAGAIN does not mean "nothing moved". Plain
         * "eagain" refuses and moves nothing. "eagain-gone" models the
         * scope disappearing under the run: the stat files are removed
         * inside the batch window, so the post-write classification has
         * nothing to read (the unverifiable state). */
        if (g_specs[i].unlink_stat) {
            (void)unlink(g_stat_path);
            (void)unlink(g_current_path);
        } else if (g_specs[i].moved_pages > 0) {
            long long moved = g_specs[i].moved_pages * PAGE;
            g_stat_file = g_stat_file > moved ? g_stat_file - moved : 0;
            g_current = g_current > moved ? g_current - moved : 0;
            fixture_write();
        }
        mr_bal_test_set_write_errno(EAGAIN);
        return -1;
    }
    long long moved = g_specs[i].moved_pages * PAGE;
    g_stat_refault += g_specs[i].refault_pages;
    g_stat_file = g_stat_file > moved ? g_stat_file - moved : 0;
    g_current = g_current > moved ? g_current - moved : 0;
    fixture_write();
    return (long)length;
}

static uint32_t psi_read(void)
{
    int i = g_psi_index < g_psi_count ? g_psi_index : g_psi_count - 1;
    g_psi_index++;
    return (uint32_t)g_psi[i];
}

static int zram_read(int64_t *compr)
{
    int i = g_zram_index < g_zram_count ? g_zram_index : g_zram_count - 1;
    g_zram_index++;
    if (g_zram[i] < 0) return -1;
    *compr = g_zram[i];
    return 0;
}

static int swap_read(int64_t *pin, int64_t *pout)
{
    int i = g_swap_index < g_swap_count ? g_swap_index : g_swap_count - 1;
    g_swap_index++;
    if (g_swap_in[i] < 0 || g_swap_out[i] < 0) return -1;
    *pin = g_swap_in[i];
    *pout = g_swap_out[i];
    return 0;
}

static int local_psi_read(int scope_fd, uint32_t *some_centi)
{
    (void)scope_fd;
    int i = g_local_psi_index < g_local_psi_count
                ? g_local_psi_index : g_local_psi_count - 1;
    g_local_psi_index++;
    if (g_local_psi[i] < 0) return -1;
    *some_centi = (uint32_t)g_local_psi[i];
    return 0;
}

/* "a,b,c" -> list of long long, -1 for the token "none". Returns count. */
static int parse_ll_list(const char *text, long long *out, int cap)
{
    int n = 0;
    char buffer[1024];
    snprintf(buffer, sizeof(buffer), "%s", text);
    for (char *token = strtok(buffer, ",");
         token != NULL && n < cap;
         token = strtok(NULL, ",")) {
        if (strcmp(token, "none") == 0) out[n++] = -1;
        else out[n++] = strtoll(token, NULL, 10);
    }
    return n;
}

static int parse_swap_list(const char *text, int cap)
{
    char buffer[1024];
    snprintf(buffer, sizeof(buffer), "%s", text);
    int n = 0;
    for (char *token = strtok(buffer, ",");
         token != NULL && n < cap;
         token = strtok(NULL, ",")) {
        if (strcmp(token, "unavailable") == 0) {
            g_swap_in[n] = -1;
            g_swap_out[n] = -1;
            n++;
            continue;
        }
        char *colon = strchr(token, ':');
        if (colon == NULL) return -1;
        *colon = '\0';
        g_swap_in[n] = strtoll(token, NULL, 10);
        g_swap_out[n] = strtoll(colon + 1, NULL, 10);
        n++;
    }
    return n;
}

int main(int argc, char **argv)
{
    /* argv[16] probe-bytes, argv[17] local-psi-list and argv[18]
     * stat-shape are OPTIONAL R8 additions; every existing 16-argv call
     * keeps working unchanged. */
    if (argc < 16 || argc > 19) {
        fprintf(stderr, "usage: %s <scope-dir> <spec;..> <psi-list> "
                "<budget> <batch-start> <batch-min> <max-batches> "
                "<psi-stop> <psi-rise> <refault-limit-pages> <min-yield> "
                "<zram-limit> <swap-limit> <zram-list> <swap-list> "
                "[probe-bytes] [local-psi-list]\n",
                argv[0]);
        return 2;
    }
    const char *scope_dir = argv[1];

    /* specs */
    {
        char buffer[2048];
        snprintf(buffer, sizeof(buffer), "%s", argv[2]);
        for (char *token = strtok(buffer, ";");
             token != NULL && g_spec_count < MAX_STEPS;
             token = strtok(NULL, ";")) {
            long long moved = 0, refault = 0;
            if (strcmp(token, "eagain") == 0) {
                g_specs[g_spec_count].accept = 0;
            } else if (strcmp(token, "eagain-gone") == 0) {
                g_specs[g_spec_count].accept = 0;
                g_specs[g_spec_count].unlink_stat = 1;
            } else if (strncmp(token, "eagain:", 7) == 0) {
                g_specs[g_spec_count].accept = 0;
                g_specs[g_spec_count].moved_pages =
                    strtoll(token + 7, NULL, 10);
            } else if (sscanf(token, "accept:%lld:%lld", &moved, &refault) == 2) {
                g_specs[g_spec_count].accept = 1;
                g_specs[g_spec_count].moved_pages = moved;
                g_specs[g_spec_count].refault_pages = refault;
            } else {
                fprintf(stderr, "bad spec %s\n", token);
                return 2;
            }
            g_spec_count++;
        }
    }

    g_psi_armed = strcmp(argv[3], "none") != 0;
    if (g_psi_armed) g_psi_count = parse_ll_list(argv[3], g_psi, MAX_STEPS * 2 + 4);
    /* "unavailable" INJECTS a failing reader (fail-closed exercises);
     * "none" restores the real system read. */
    if (strcmp(argv[14], "unavailable") == 0) {
        g_zram[0] = -1;
        g_zram_count = 1;
        g_zram_armed = 1;
    } else if (strcmp(argv[14], "none") != 0) {
        g_zram_count = parse_ll_list(argv[14], g_zram, MAX_STEPS * 2 + 4);
        g_zram_armed = 1;
    }
    if (strcmp(argv[15], "unavailable") == 0) {
        g_swap_in[0] = -1;
        g_swap_out[0] = -1;
        g_swap_count = 1;
        g_swap_armed = 1;
    } else if (strcmp(argv[15], "none") != 0) {
        g_swap_count = parse_swap_list(argv[15], MAX_STEPS * 2 + 4);
        g_swap_armed = 1;
    }
    if (argc > 17 && strcmp(argv[17], "none") != 0) {
        /* "unavailable" = every local read fails (fail-closed paths). */
        if (strcmp(argv[17], "unavailable") == 0) {
            g_local_psi[0] = -1;
            g_local_psi_count = 1;
        } else {
            g_local_psi_count =
                parse_ll_list(argv[17], g_local_psi, MAX_STEPS * 2 + 4);
        }
        g_local_psi_armed = 1;
    }
    if (argc > 18 && strcmp(argv[18], "no-refault-key") == 0)
        g_omit_refault_key = 1;

    /* fixture */
    snprintf(g_stat_path, sizeof(g_stat_path), "%s/memory.stat", scope_dir);
    snprintf(g_current_path, sizeof(g_current_path), "%s/memory.current",
             scope_dir);
    g_stat_anon = 0;
    g_stat_file = 16 * 1024 * 1024;
    g_stat_refault = 0;
    g_current = 32 * 1024 * 1024;
    fixture_write();

    struct mr_bal_adaptive_config config;
    memset(&config, 0, sizeof(config));
    config.budget_bytes = strtoull(argv[4], NULL, 10);
    config.batch_start_bytes = strtoull(argv[5], NULL, 10);
    config.batch_min_bytes = strtoull(argv[6], NULL, 10);
    config.max_batches = (uint32_t)strtoul(argv[7], NULL, 10);
    config.psi_stop_centi = (uint32_t)strtoul(argv[8], NULL, 10);
    config.psi_rise_centi = (uint32_t)strtoul(argv[9], NULL, 10);
    config.refault_limit_bytes =
        (uint64_t)strtoull(argv[10], NULL, 10) * (uint64_t)PAGE;
    config.min_yield_centi = (uint32_t)strtoul(argv[11], NULL, 10);
    config.zram_cost_limit_bytes = strtoull(argv[12], NULL, 10);
    config.swap_io_limit_pages_per_s = strtoull(argv[13], NULL, 10);
    if (argc > 16) config.probe_bytes = strtoull(argv[16], NULL, 10);

    mr_bal_set_write_hook(hook);
    if (g_psi_armed) mr_bal_test_set_psi_reader(psi_read);
    if (g_zram_armed) mr_bal_test_set_zram_reader(zram_read);
    if (g_swap_armed) mr_bal_test_set_swap_reader(swap_read);
    if (g_local_psi_armed) mr_bal_test_set_local_psi_reader(local_psi_read);

    int fd = open(scope_dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) {
        perror("open scope");
        return 2;
    }
    struct mr_bal_run_result result;
    int rc = mr_bal_reclaim_run_adaptive(fd, &config, &result);
    (void)close(fd);

    printf("rc=%d\n", rc);
    printf("status=%s\n", mr_bal_run_status_name(result.status));
    printf("stop=%s\n", mr_bal_stop_name(result.stop_reason));
    printf("caps=%s\n", mr_bal_caps_name(result.caps));
    printf("attempts=%u\n", result.batches_attempted);
    printf("accepted_batches=%u\n", result.batches_accepted);
    printf("rejected_batches=%u\n", result.batches_rejected);
    printf("accepted_bytes=%llu\n", (unsigned long long)result.accepted_bytes);
    printf("requested_bytes=%llu\n", (unsigned long long)result.requested_bytes);
    printf("probe_accept_centi=%lld\n", (long long)result.probe_accept_centi);
    printf("eagain_delta_bytes=%lld\n",
           (long long)result.eagain_observed_delta_bytes);
    printf("zram_delta_bytes=%lld\n", (long long)result.zram_compr_delta_bytes);
    printf("swap_rate_pages_per_s=%lld\n",
           (long long)result.swap_io_pages_per_s);
    printf("error=%d\n", result.error_code);

    /* Every write the seam saw, in order, as the requested byte count
     * parsed from the write text itself (the length cannot distinguish
     * two sizes with the same digit count). Probe writes keep their
     * "0" request so the Python test can skip them. */
    printf("writes=");
    long count = mr_bal_write_log_count();
    long start = count > 64 ? count - 64 : 0;
    for (long i = start; i < count; i++) {
        const char *text = mr_bal_write_log_text(i);
        long long bytes = strtoll(text, NULL, 10);
        printf("%s%lld", i == start ? "" : ",", bytes);
    }
    printf("\n");
    return 0;
}
