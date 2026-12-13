/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Behavioural harness for the D2 pressure-adaptive reclaim run
 * (mr_bal_reclaim_run_adaptive).
 *
 * Same design as balance_reclaim_harness.c (errno injection in-process), plus
 * three fakes the adaptive loop needs:
 *
 *   - a global PSI reader override: values are served from a list, one per
 *     read, so the pre-write check and every between-batch review are
 *     scripted;
 *   - a LOCAL PSI source for the target cgroup (issue #33): the 11th
 *     argument <local-psi-list> scripts it. The default (argument absent)
 *     is "unavailable" — a rise guard armed without a local list fails
 *     closed, which is the new semantic old callers must not rely on;
 *   - a fake kernel: the write hook updates the fixture memory.stat after
 *     each accepted batch (file charge drops by `moved` pages, the
 *     workingset_refault_file counter grows by `refault` pages), exactly what
 *     the loop's between-batch reads observe on a real scope.
 *
 * Usage:
 *   harness <scope-dir> <spec;spec;...> <psi-list> <budget> <batch-start>
 *           <batch-min> <max-batches> <psi-stop> <psi-rise>
 *           <refault-limit-pages> [local-psi-list]
 *
 * spec:  accept:<moved_pages>:<refault_pages>[:<local_after_centi>] | eagain
 * One spec per reclaim batch (the zero-byte capability probe is not a batch).
 * The optional fourth field rewrites the fixture memory.pressure to
 * some avg10 = local_after/100.00 after that batch's accepted write (real
 * mode only), which is how a mid-round LOCAL rise is scripted through the
 * genuine file. eagain never rewrites.
 * psi-list: comma-separated hundredth-percent values, one per GLOBAL read.
 *
 * local-psi-list (optional 11th parameter; absent means "unavailable"):
 *   none | unavailable  the injected reader answers -1 on every call
 *                       (fail closed: the round is refused before any write
 *                       while psi-rise is armed)
 *   <centi>[,<centi>…]  comma-separated hundredth-percent values served by
 *                       the injected reader in LOCAL READ CALL ORDER, the
 *                       last repeating once the list runs out; the token
 *                       "none" makes that one call answer -1 (mid-round
 *                       read failure). The fixture memory.pressure is also
 *                       created from the first value, so a real read path
 *                       would see a plausible file;
 *   real:<centi>        no seam at all: the fixture memory.pressure is
 *                       written with some avg10 = centi/100.00 and the real
 *                       mr_bal_local_psi_some_centi() parses it;
 *   real:none           real reader, no memory.pressure file (ENOENT);
 *   real:bad            real reader, malformed file ("some avg10=abc");
 *   real:nosome         real reader, file carries only a "full" line.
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

static int g_spec_count;
static struct {
    int accept;
    unsigned long moved_pages;
    unsigned long refault_pages;
    int has_local;              /* spec carried a local_after field */
    unsigned long local_after;  /* centi written to the fixture after it */
} g_specs[MAX_STEPS];
static int g_batch_index;

static uint32_t g_psi[MAX_STEPS * 2 + 4];
static int g_psi_count;
static int g_psi_index;

static char g_stat_path[512];
static char g_pressure_path[512];
static unsigned long g_file_pages;      /* fake scope file charge, pages */
static unsigned long g_refault_file;    /* fake workingset_refault_file */
static int g_probe_calls;
static int g_batch_calls;

/* ---- local PSI source (issue #33) ------------------------------------- */

/* Injected list mode: one entry per local read call, "ok" 0 = that call
 * answers -1 (unavailable), mirroring the exported reader's 0/-1 contract. */
static uint32_t g_local_list[MAX_STEPS * 2 + 4];
static uint8_t g_local_ok[MAX_STEPS * 2 + 4];
static int g_local_count;
static int g_local_index;

/* Real mode: no seam installed, the loop reads the fixture file itself. */
static int g_local_real;        /* 1 = real reader, no seam */
static int g_local_file_missing;
static int g_local_file_bad;
static int g_local_file_nosome;
static uint32_t g_local_centi;  /* current local some avg10, centi */

/* Rewrite the fixture memory.pressure the way the kernel maintains it: the
 * "some" line first, then "full", both newline-terminated, two decimals.
 * A file the test deliberately chmod'd 000 cannot be reopened here; the
 * silent failure keeps the unreadable file in place, which is the point. */
static void write_pressure_file(void)
{
    FILE *fh = fopen(g_pressure_path, "w");
    if (fh == NULL) return;
    if (g_local_file_bad) {
        fprintf(fh, "some avg10=abc avg60=0.00 avg300=0.00 total 0 0 0\n");
        fprintf(fh, "full avg10=0.00 avg60=0.00 avg300=0.00 total 0 0 0\n");
    } else if (g_local_file_nosome) {
        /* No "some" line at all: a full-only file is not a reading. */
        fprintf(fh, "full avg10=0.00 avg60=0.00 avg300=0.00 total 0 0 0\n");
    } else {
        fprintf(fh, "some avg10=%lu.%02lu avg60=0.00 avg300=0.00 total 0 0 0\n",
                (unsigned long)(g_local_centi / 100u),
                (unsigned long)(g_local_centi % 100u));
        fprintf(fh, "full avg10=0.00 avg60=0.00 avg300=0.00 total 0 0 0\n");
    }
    fclose(fh);
}

static int local_list_reader(int scope_fd, uint32_t *out_centi)
{
    (void)scope_fd;
    int index = g_local_index < g_local_count ? g_local_index
                                              : g_local_count - 1;
    if (g_local_index < g_local_count) g_local_index++;
    if (!g_local_ok[index]) return -1;
    *out_centi = g_local_list[index];
    return 0;
}

/* Parse the optional 11th parameter into the local source state.
 * Returns 0 on success, -1 on a malformed list. */
static int setup_local(const char *spec)
{
    /* Absent argument behaves exactly like "unavailable": the rise guard
     * is fail-closed until a local source is provided (new semantic; old
     * callers without the parameter never relied on it). */
    const char *list = (spec == NULL) ? "unavailable" : spec;
    if (strcmp(list, "unavailable") == 0 || strcmp(list, "none") == 0) {
        g_local_ok[0] = 0;
        g_local_count = 1;
        return 0;
    }
    if (strncmp(list, "real:", 5) == 0) {
        const char *value = list + 5;
        g_local_real = 1;
        if (strcmp(value, "none") == 0) {
            g_local_file_missing = 1;
            return 0;
        }
        if (strcmp(value, "bad") == 0) {
            g_local_file_bad = 1;
            return 0;
        }
        if (strcmp(value, "nosome") == 0) {
            g_local_file_nosome = 1;
            return 0;
        }
        char *end = NULL;
        unsigned long v = strtoul(value, &end, 10);
        if (end == value || *end != '\0') return -1;
        g_local_centi = (uint32_t)v;
        return 0;
    }
    /* Comma-separated centi values, "none" tokens for call-level failure. */
    const char *cursor = list;
    while (*cursor != '\0' && g_local_count < (int)(MAX_STEPS * 2 + 4)) {
        if (strncmp(cursor, "none", 4) == 0 &&
            (cursor[4] == ',' || cursor[4] == '\0')) {
            g_local_ok[g_local_count] = 0;
            g_local_list[g_local_count] = 0;
            g_local_count++;
            cursor += cursor[4] == ',' ? 5 : 4;
            continue;
        }
        char *end = NULL;
        unsigned long v = strtoul(cursor, &end, 10);
        if (end == cursor || (*end != ',' && *end != '\0')) return -1;
        g_local_ok[g_local_count] = 1;
        g_local_list[g_local_count] = (uint32_t)v;
        g_local_count++;
        cursor = *end == ',' ? end + 1 : end;
    }
    if (g_local_count == 0) return -1;
    /* The fixture file is created from the first value so that a real read
     * path would see a plausible memory.pressure even in seam mode. */
    g_local_centi = g_local_list[0];
    return 0;
}

/* ---- global PSI list and fake kernel ----------------------------------- */

static uint32_t psi_hook(void)
{
    int index = g_psi_index < g_psi_count ? g_psi_index : g_psi_count - 1;
    if (g_psi_index < g_psi_count) g_psi_index++;
    return g_psi[index];
}

static void rewrite_stat(void)
{
    FILE *fh = fopen(g_stat_path, "w");
    if (fh == NULL) return;
    /* Real cgroup v2 memory.stat: byte counts for file/anon, page counts
     * for workingset_refault_file. The loop parses the same units. */
    fprintf(fh, "anon 0\nfile %lu\nworkingset_refault_file %lu\n",
            g_file_pages * 4096ul, g_refault_file);
    fclose(fh);
}

static long hook(int fd, const char *text, unsigned long length)
{
    (void)fd;
    /* The capability probe is a zero-byte request; it always succeeds here
     * and consumes no spec. */
    if (strncmp(text, "0 ", 2) == 0) {
        g_probe_calls++;
        return (long)length;
    }
    int index = g_batch_index < g_spec_count ? g_batch_index : g_spec_count - 1;
    g_batch_index++;
    g_batch_calls++;
    if (!g_specs[index].accept) {
        errno = EAGAIN;
        return -1;
    }
    if (g_specs[index].moved_pages > g_file_pages)
        g_file_pages = 0;
    else
        g_file_pages -= g_specs[index].moved_pages;
    g_refault_file += g_specs[index].refault_pages;
    rewrite_stat();
    if (g_specs[index].has_local) {
        g_local_centi = (uint32_t)g_specs[index].local_after;
        if (g_local_real) write_pressure_file();
    }
    return (long)length;
}

int main(int argc, char **argv)
{
    if (argc != 11 && argc != 12) {
        fprintf(stderr, "usage: %s <scope> <specs> <psi-list> <budget> "
                        "<batch-start> <batch-min> <max> <psi-stop> "
                        "<psi-rise> <refault-pages> [local-psi-list]\n",
                argv[0]);
        return 2;
    }
    /* specs */
    char *cursor = argv[2];
    while (*cursor != '\0' && g_spec_count < MAX_STEPS) {
        char spec[64];
        int n = 0;
        while (*cursor != '\0' && *cursor != ';' && n < 63) spec[n++] = *cursor++;
        spec[n] = '\0';
        if (*cursor == ';') cursor++;
        if (strncmp(spec, "eagain", 6) == 0) {
            g_specs[g_spec_count].accept = 0;
        } else {
            unsigned long moved = 0, refault = 0, local_after = 0;
            int parsed = 0;
            if (sscanf(spec, "accept:%lu:%lu%n", &moved, &refault,
                       &parsed) != 2) {
                fprintf(stderr, "bad spec: %s\n", spec);
                return 2;
            }
            g_specs[g_spec_count].accept = 1;
            g_specs[g_spec_count].moved_pages = moved;
            g_specs[g_spec_count].refault_pages = refault;
            if (spec[parsed] == ':') {
                int extra = 0;
                if (sscanf(spec + parsed + 1, "%lu%n", &local_after,
                           &extra) != 1 || spec[parsed + 1 + extra] != '\0') {
                    fprintf(stderr, "bad spec: %s\n", spec);
                    return 2;
                }
                g_specs[g_spec_count].has_local = 1;
                g_specs[g_spec_count].local_after = local_after;
            }
        }
        g_spec_count++;
    }
    /* psi list */
    cursor = argv[3];
    while (*cursor != '\0' && g_psi_count < MAX_STEPS * 2 + 4) {
        char *end = NULL;
        unsigned long value = strtoul(cursor, &end, 10);
        g_psi[g_psi_count++] = (uint32_t)value;
        cursor = (*end == ',') ? end + 1 : end;
        if (*end == '\0') break;
    }
    /* local psi source (optional 11th parameter) */
    if (setup_local(argc == 12 ? argv[11] : NULL) != 0) {
        fprintf(stderr, "bad local-psi-list: %s\n",
                argc == 12 ? argv[11] : "(absent)");
        return 2;
    }

    snprintf(g_stat_path, sizeof(g_stat_path), "%s/memory.stat", argv[1]);
    snprintf(g_pressure_path, sizeof(g_pressure_path), "%s/memory.pressure",
             argv[1]);
    g_file_pages = 512 * 256; /* 512 MiB in 4 KiB pages */
    g_refault_file = 0;
    rewrite_stat();
    /* Fixture memory.pressure: real mode maintains the genuine file the
     * loop reads through openat(); the seam modes create the plausible
     * first-value file too (harmless: the seam never opens it), except
     * when the file is meant to be missing. */
    if (g_local_real && g_local_file_missing)
        unlink(g_pressure_path);
    else if (!g_local_file_missing)
        write_pressure_file();

    struct mr_bal_adaptive_config cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.budget_bytes = strtoull(argv[4], NULL, 10);
    cfg.batch_start_bytes = strtoull(argv[5], NULL, 10);
    cfg.batch_min_bytes = strtoull(argv[6], NULL, 10);
    cfg.max_batches = (uint32_t)strtoul(argv[7], NULL, 10);
    cfg.psi_stop_centi = (uint32_t)strtoul(argv[8], NULL, 10);
    cfg.psi_rise_centi = (uint32_t)strtoul(argv[9], NULL, 10);
    cfg.refault_limit_bytes =
        strtoull(argv[10], NULL, 10) * 4096ull;
    cfg.min_yield_centi = 2000; /* 20% of the requested batch must move */

    mr_bal_set_write_hook(hook);
    mr_bal_test_set_psi_reader(psi_hook);
    if (!g_local_real) mr_bal_test_set_local_psi_reader(local_list_reader);
    /* The decision log is process-lifetime state; a run reads it back whole
     * only if it starts from an empty ring. */
    mr_bal_test_clear_psi_log();

    int fd = open(argv[1], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) { perror("open scope"); return 1; }
    struct mr_bal_run_result result;
    int rc = mr_bal_reclaim_run_adaptive(fd, &cfg, &result);
    close(fd);
    if (rc != 0) return 1;

    printf("status=%s\n", mr_bal_run_status_name(result.status));
    printf("caps=%s\n", mr_bal_caps_name(result.caps));
    printf("stop=%s\n", mr_bal_stop_name(result.stop_reason));
    printf("requested=%llu\n", (unsigned long long)result.requested_bytes);
    printf("accepted=%llu\n", (unsigned long long)result.accepted_bytes);
    printf("attempted=%u\n", result.batches_attempted);
    printf("accepted_batches=%u\n", result.batches_accepted);
    printf("rejected_batches=%u\n", result.batches_rejected);
    printf("error_code=%d\n", (int)result.error_code);
    printf("stopped_early=%d\n", (int)result.stopped_early);
    printf("batch_calls=%d\n", g_batch_calls);
    printf("probe_calls=%d\n", g_probe_calls);
    /* D2-B PSI telemetry: -1 means "not observed", never 0. */
    printf("global_psi_last=%lld\n",
           (long long)result.global_psi_last_centi);
    printf("local_psi_round_start=%lld\n",
           (long long)result.local_psi_round_start_centi);
    printf("local_psi_last=%lld\n",
           (long long)result.local_psi_last_centi);
    printf("local_psi_available=%lld\n",
           (long long)result.local_psi_available);
    /* PSI decision log of this run (cleared above, so indices start at 0):
     * psi_log_<i>=<source>:<value>:<threshold>:<batch>:<decision> */
    long log_count = mr_bal_psi_log_count();
    printf("psi_log_count=%ld\n", log_count);
    for (long i = 0; i < log_count; i++) {
        printf("psi_log_%ld=%s:%lld:%lld:%ld:%s\n", i,
               mr_bal_psi_log_source(i), mr_bal_psi_log_value(i),
               mr_bal_psi_log_threshold(i), mr_bal_psi_log_batch(i),
               mr_bal_psi_log_decision(i));
    }
    /* Final issue #33 contract output: stop attribution and the per-run
     * event log. Every event one line: batch,source,kind,value,threshold
     * (source 1=global 2=local; kind 1=sample 2=stop 3=shrink; a missing
     * reading prints as -1, never 0). */
    printf("psi_local_available=%u\n", (unsigned)result.psi_local_available);
    printf("psi_local_round_start=%d\n", (int)result.psi_local_round_start_centi);
    printf("stop_psi_source=%s\n",
           result.stop_psi_source == 1 ? "global"
           : result.stop_psi_source == 2 ? "local" : "none");
    printf("stop_psi_value=%lld\n",
           result.stop_psi_value_centi == MR_BAL_PSI_VALUE_UNKNOWN
               ? -1LL : (long long)result.stop_psi_value_centi);
    printf("stop_psi_threshold=%u\n", result.stop_psi_threshold_centi);
    printf("stop_batch_index=%u\n", result.stop_batch_index);
    printf("psi_event_count=%u\n", result.psi_event_count);
    for (uint32_t e = 0; e < result.psi_event_count; e++) {
        printf("psi_event=%s\n", mr_bal_psi_event_line(&result.psi_events[e]));
    }
    return 0;
}
