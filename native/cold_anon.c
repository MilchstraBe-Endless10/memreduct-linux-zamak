/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: cold anonymous page evidence.  See native/cold_anon.h.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "cold_anon.h"

#define MIB (1024ull * 1024ull)

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void sleep_ms(int64_t ms)
{
    if (ms <= 0) return;
    struct timespec ts;
    ts.tv_sec = (time_t)(ms / 1000);
    ts.tv_nsec = (long)((ms % 1000) * 1000000L);
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {
    }
}

static ssize_t read_text(const char *path, char *buf, size_t cap)
{
    if (!path || !buf || cap == 0) return -1;
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    size_t got = fread(buf, 1, cap - 1, f);
    int err = ferror(f);
    int saved = errno;
    fclose(f);
    if (got == 0 && err) {
        errno = saved;
        return -1;
    }
    buf[got] = '\0';
    return (ssize_t)got;
}

static int parse_psi_some_centi(const char *path, int64_t *out)
{
    char text[1024];
    if (read_text(path, text, sizeof text) < 0) return -1;
    char *line = strstr(text, "some ");
    if (!line) return -1;
    char *p = strstr(line, "avg10=");
    if (!p) return -1;
    char *end = NULL;
    double v = strtod(p + 6, &end);
    if (end == p + 6 || v < 0.0 || v > 100.0) return -1;
    *out = (int64_t)(v * 100.0 + 0.5);
    return 0;
}

void mr_cold_anon_config_default(struct mr_cold_anon_config *cfg)
{
    if (!cfg) return;
    memset(cfg, 0, sizeof *cfg);
    cfg->min_window_ms = 1000;
    cfg->min_inactive_fraction_percent = 40;
    cfg->sufficient_inactive_fraction_percent = 60;
    cfg->max_refault_pages_per_s = 64;
    cfg->max_activate_pages_per_s = 32;
    cfg->max_psi_some_centi = 500;
    cfg->cold_fraction_percent = 50;
    cfg->min_candidate_bytes = 16ull * MIB;
}

int mr_cold_anon_read_sample(const char *cgroup_dir, const char *psi_path,
                             struct mr_cold_anon_sample *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->psi_some_avg10_centi = -1;
    out->t_ms = now_ms();
    if (!cgroup_dir || !cgroup_dir[0]) return -1;
    char path[512], text[16384];
    snprintf(path, sizeof path, "%s/memory.stat", cgroup_dir);
    if (read_text(path, text, sizeof text) < 0) return -1;
    int have_anon = 0, have_inactive = 0, have_active = 0;
    int have_refault = 0, have_activate = 0, have_scan = 0, have_steal = 0;
    for (char *line = text; line && *line; ) {
        char key[64];
        unsigned long long v = 0;
        if (sscanf(line, "%63s %llu", key, &v) == 2) {
            if (!strcmp(key, "anon")) { out->anon_bytes = (int64_t)v; have_anon = 1; }
            else if (!strcmp(key, "inactive_anon")) { out->inactive_anon_bytes = (int64_t)v; have_inactive = 1; }
            else if (!strcmp(key, "active_anon")) { out->active_anon_bytes = (int64_t)v; have_active = 1; }
            else if (!strcmp(key, "swapcached")) out->swapcached_bytes = (int64_t)v;
            else if (!strcmp(key, "workingset_refault_anon")) { out->refault_anon_pages = (int64_t)v; have_refault = 1; }
            else if (!strcmp(key, "workingset_activate_anon")) { out->activate_anon_pages = (int64_t)v; have_activate = 1; }
            else if (!strcmp(key, "workingset_restore_anon")) out->restore_anon_pages = (int64_t)v;
            else if (!strcmp(key, "pgscan")) { out->pgscan_pages = (int64_t)v; have_scan = 1; }
            else if (!strcmp(key, "pgsteal")) { out->pgsteal_pages = (int64_t)v; have_steal = 1; }
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    const char *psi = (psi_path && psi_path[0]) ? psi_path
                                                : "/proc/pressure/memory";
    if (parse_psi_some_centi(psi, &out->psi_some_avg10_centi) != 0) return -1;
    out->valid = have_anon && have_inactive && have_active && have_refault &&
                 have_activate && have_scan && have_steal;
    return out->valid ? 0 : -1;
}

static int64_t rate_per_s(int64_t delta, int64_t window_ms)
{
    if (window_ms <= 0) return 0;
    return (int64_t)((double)delta * 1000.0 / (double)window_ms);
}

static int64_t pct_i64(int64_t value, uint32_t percent)
{
    if (value <= 0 || percent == 0) return 0;
    if (percent > 100) percent = 100;
    return (value / 100) * (int64_t)percent +
           ((value % 100) * (int64_t)percent) / 100;
}

int mr_cold_anon_evaluate(const struct mr_cold_anon_sample *before,
                          const struct mr_cold_anon_sample *after,
                          const struct mr_cold_anon_config *cfg,
                          struct mr_cold_anon_evidence *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->confidence = MR_COLD_UNKNOWN;
    out->reason = MR_COLD_REASON_MISSING_TELEMETRY;
    out->psi_some_avg10_centi = -1;
    struct mr_cold_anon_config local;
    if (!cfg) {
        mr_cold_anon_config_default(&local);
        cfg = &local;
    }
    if (!before || !after || !before->valid || !after->valid) return -1;
    int64_t window = after->t_ms - before->t_ms;
    out->window_ms = window;
    if (window < (int64_t)cfg->min_window_ms) {
        out->reason = MR_COLD_REASON_WINDOW_TOO_SHORT;
        return -1;
    }
    if (after->refault_anon_pages < before->refault_anon_pages ||
        after->activate_anon_pages < before->activate_anon_pages ||
        after->restore_anon_pages < before->restore_anon_pages ||
        after->pgscan_pages < before->pgscan_pages ||
        after->pgsteal_pages < before->pgsteal_pages) {
        out->reason = MR_COLD_REASON_COUNTER_RESET;
        return -1;
    }
    out->valid = 1;
    out->anon_bytes = after->anon_bytes;
    out->inactive_anon_bytes = after->inactive_anon_bytes;
    out->active_anon_bytes = after->active_anon_bytes;
    out->swapcached_bytes = after->swapcached_bytes;
    out->refault_anon_delta_pages =
        after->refault_anon_pages - before->refault_anon_pages;
    out->activate_anon_delta_pages =
        after->activate_anon_pages - before->activate_anon_pages;
    out->restore_anon_delta_pages =
        after->restore_anon_pages - before->restore_anon_pages;
    out->pgscan_delta_pages = after->pgscan_pages - before->pgscan_pages;
    out->pgsteal_delta_pages = after->pgsteal_pages - before->pgsteal_pages;
    out->refault_anon_pages_per_s =
        rate_per_s(out->refault_anon_delta_pages, window);
    out->activate_anon_pages_per_s =
        rate_per_s(out->activate_anon_delta_pages, window);
    out->pgsteal_pages_per_s = rate_per_s(out->pgsteal_delta_pages, window);
    out->psi_some_avg10_centi = after->psi_some_avg10_centi;
    out->observed_inactive_anon_bytes = after->inactive_anon_bytes;
    if (after->anon_bytes > 0) {
        int64_t frac = after->inactive_anon_bytes * 100 / after->anon_bytes;
        if (frac < 0) frac = 0;
        if (frac > 100) frac = 100;
        out->inactive_fraction_percent = (int)frac;
    }
    if (after->anon_bytes <= 0 ||
        out->inactive_fraction_percent <
            (int)cfg->min_inactive_fraction_percent) {
        out->confidence = MR_COLD_NONE;
        out->reason = MR_COLD_REASON_LOW_INACTIVE;
        return 0;
    }
    if (out->refault_anon_pages_per_s >
        (int64_t)cfg->max_refault_pages_per_s) {
        out->confidence = MR_COLD_NONE;
        out->reason = MR_COLD_REASON_HIGH_REFAULT;
        return 0;
    }
    if (out->activate_anon_pages_per_s >
        (int64_t)cfg->max_activate_pages_per_s) {
        out->confidence = MR_COLD_NONE;
        out->reason = MR_COLD_REASON_HIGH_ACTIVATE;
        return 0;
    }
    if (out->psi_some_avg10_centi > (int64_t)cfg->max_psi_some_centi) {
        out->confidence = MR_COLD_WEAK;
        out->reason = MR_COLD_REASON_HIGH_PSI;
        return 0;
    }
    if (out->inactive_fraction_percent >=
        (int)cfg->sufficient_inactive_fraction_percent) {
        out->confidence = MR_COLD_SUFFICIENT;
        out->reason = MR_COLD_REASON_SUFFICIENT;
        out->estimated_cold_bytes =
            pct_i64(after->inactive_anon_bytes, cfg->cold_fraction_percent);
        out->candidate_allowed =
            out->estimated_cold_bytes >= (int64_t)cfg->min_candidate_bytes;
        return 0;
    }
    out->confidence = MR_COLD_WEAK;
    out->reason = MR_COLD_REASON_INSUFFICIENT_EVIDENCE;
    return 0;
}

int mr_cold_anon_sample(const char *cgroup_dir, const char *psi_path,
                        uint32_t window_ms,
                        const struct mr_cold_anon_config *cfg,
                        struct mr_cold_anon_evidence *out)
{
    struct mr_cold_anon_sample before, after;
    if (mr_cold_anon_read_sample(cgroup_dir, psi_path, &before) != 0)
        return -1;
    sleep_ms((int64_t)window_ms);
    if (mr_cold_anon_read_sample(cgroup_dir, psi_path, &after) != 0)
        return -1;
    return mr_cold_anon_evaluate(&before, &after, cfg, out);
}

const char *mr_cold_confidence_name(enum mr_cold_confidence confidence)
{
    switch (confidence) {
    case MR_COLD_NONE: return "none";
    case MR_COLD_WEAK: return "weak";
    case MR_COLD_SUFFICIENT: return "sufficient";
    default: return "unknown";
    }
}

const char *mr_cold_reason_name(enum mr_cold_reason reason)
{
    switch (reason) {
    case MR_COLD_REASON_MISSING_TELEMETRY: return "missing_telemetry";
    case MR_COLD_REASON_WINDOW_TOO_SHORT: return "window_too_short";
    case MR_COLD_REASON_COUNTER_RESET: return "counter_reset";
    case MR_COLD_REASON_LOW_INACTIVE: return "low_inactive";
    case MR_COLD_REASON_HIGH_REFAULT: return "high_refault";
    case MR_COLD_REASON_HIGH_ACTIVATE: return "high_activate";
    case MR_COLD_REASON_HIGH_PSI: return "high_psi";
    case MR_COLD_REASON_INSUFFICIENT_EVIDENCE: return "insufficient_evidence";
    case MR_COLD_REASON_SUFFICIENT: return "sufficient";
    default: return "none";
    }
}
