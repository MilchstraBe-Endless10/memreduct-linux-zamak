/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R13: read-only swap backend diagnosis.  See native/swap_backend.h.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "swap_backend.h"
#include "zram_stats.h"

#define KIB 1024ull
#define MIB (1024ull * 1024ull)

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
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

static int parse_u64_file(const char *path, uint64_t *out)
{
    char text[128];
    if (read_text(path, text, sizeof text) < 0) return -1;
    char *end = NULL;
    errno = 0;
    unsigned long long v = strtoull(text, &end, 10);
    if (end == text || errno != 0) return -1;
    *out = (uint64_t)v;
    return 0;
}

static int parse_meminfo(const char *path, struct mr_swap_backend *out)
{
    char text[16384];
    if (read_text(path, text, sizeof text) < 0) return -1;
    int have_total = 0, have_avail = 0, have_swap_total = 0;
    int have_swap_free = 0, have_swap_cached = 0, have_anon = 0;
    int have_cached = 0;
    for (char *line = text; line && *line; ) {
        char key[64];
        unsigned long long v = 0;
        if (sscanf(line, "%63[^:]: %llu", key, &v) == 2) {
            uint64_t bytes = (uint64_t)v * KIB;
            if (!strcmp(key, "MemTotal")) { out->mem_total_bytes = bytes; have_total = 1; }
            else if (!strcmp(key, "MemAvailable")) { out->mem_available_bytes = bytes; have_avail = 1; }
            else if (!strcmp(key, "SwapTotal")) { out->swap_total_bytes = bytes; have_swap_total = 1; }
            else if (!strcmp(key, "SwapFree")) { out->swap_free_bytes = bytes; have_swap_free = 1; }
            else if (!strcmp(key, "SwapCached")) { out->swap_cached_bytes = bytes; have_swap_cached = 1; }
            else if (!strcmp(key, "AnonPages")) { out->anon_pages_bytes = bytes; have_anon = 1; }
            else if (!strcmp(key, "Cached")) { out->cached_bytes = bytes; have_cached = 1; }
            else if (!strcmp(key, "Shmem")) out->shmem_bytes = bytes;
            else if (!strcmp(key, "SReclaimable")) out->sreclaimable_bytes = bytes;
            else if (!strcmp(key, "SUnreclaim")) out->sunreclaim_bytes = bytes;
            else if (!strcmp(key, "PageTables")) out->page_tables_bytes = bytes;
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    out->meminfo_readable = have_total && have_avail && have_swap_total &&
                            have_swap_free && have_swap_cached && have_anon &&
                            have_cached;
    return out->meminfo_readable ? 0 : -1;
}

static int parse_swaps(const char *path, struct mr_swap_backend *out)
{
    char text[8192];
    if (read_text(path, text, sizeof text) < 0) return -1;
    char *line = strchr(text, '\n');
    if (!line) return -1;
    line++;
    int header_seen = 1;
    while (line && *line) {
        char name[128], type[16];
        unsigned long long size_kb = 0, used_kb = 0;
        int prio = 0;
        if (sscanf(line, "%127s %15s %llu %llu %d", name, type, &size_kb,
                   &used_kb, &prio) == 5) {
            if (out->device_count < MR_SWAP_MAX_DEVICES) {
                struct mr_swap_device *d = &out->devices[out->device_count++];
                memset(d, 0, sizeof *d);
                snprintf(d->name, sizeof d->name, "%s", name);
                snprintf(d->type, sizeof d->type, "%s", type);
                const char *base = strrchr(name, '/');
                base = base ? base + 1 : name;
                d->kind = mr_zram_name_is_device(base) ? MR_SWAP_KIND_ZRAM
                                                       : MR_SWAP_KIND_DISK;
                d->size_bytes = (uint64_t)size_kb * KIB;
                d->used_bytes = (uint64_t)used_kb * KIB;
                d->priority = prio;
                out->total_swap_size_bytes += d->size_bytes;
                out->total_swap_used_bytes += d->used_bytes;
                if (d->kind == MR_SWAP_KIND_ZRAM) {
                    out->zram_swap_size_bytes += d->size_bytes;
                    out->zram_swap_used_bytes += d->used_bytes;
                } else {
                    out->disk_swap_size_bytes += d->size_bytes;
                    out->disk_swap_used_bytes += d->used_bytes;
                }
            }
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    out->swaps_readable = header_seen;
    out->total_swap_free_bytes =
        out->total_swap_size_bytes > out->total_swap_used_bytes
            ? out->total_swap_size_bytes - out->total_swap_used_bytes
            : 0;
    out->disk_swap_free_bytes =
        out->disk_swap_size_bytes > out->disk_swap_used_bytes
            ? out->disk_swap_size_bytes - out->disk_swap_used_bytes
            : 0;
    return out->swaps_readable ? 0 : -1;
}

static int parse_vmstat(const char *path, struct mr_swap_backend *out)
{
    char text[32768];
    if (read_text(path, text, sizeof text) < 0) return -1;
    int have_in = 0, have_out = 0, have_maj = 0, have_refault = 0;
    int have_activate = 0, have_steal = 0, have_scan = 0;
    for (char *line = text; line && *line; ) {
        char key[64];
        unsigned long long v = 0;
        if (sscanf(line, "%63s %llu", key, &v) == 2) {
            if (!strcmp(key, "pswpin")) { out->pswpin_pages = v; have_in = 1; }
            else if (!strcmp(key, "pswpout")) { out->pswpout_pages = v; have_out = 1; }
            else if (!strcmp(key, "pgmajfault")) { out->pgmajfault = v; have_maj = 1; }
            else if (!strcmp(key, "workingset_refault_anon")) { out->workingset_refault_anon = v; have_refault = 1; }
            else if (!strcmp(key, "workingset_refault_file")) out->workingset_refault_file = v;
            else if (!strcmp(key, "workingset_activate_anon")) { out->workingset_activate_anon = v; have_activate = 1; }
            else if (!strcmp(key, "workingset_restore_anon")) out->workingset_restore_anon = v;
            else if (!strcmp(key, "pgsteal_anon")) { out->pgsteal_anon = v; have_steal = 1; }
            else if (!strcmp(key, "pgscan_anon")) { out->pgscan_anon = v; have_scan = 1; }
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    out->vmstat_readable = have_in && have_out && have_maj && have_refault &&
                           have_activate && have_steal && have_scan;
    return out->vmstat_readable ? 0 : -1;
}

static int parse_psi_line(const char *line, int64_t *avg10, int64_t *avg60,
                          int64_t *avg300)
{
    const char *p = strstr(line, "avg10=");
    if (!p) return -1;
    char *end = NULL;
    double v10 = strtod(p + 6, &end);
    if (end == p + 6 || v10 < 0.0 || v10 > 100.0) return -1;
    if (avg10) *avg10 = (int64_t)(v10 * 100.0 + 0.5);
    p = strstr(line, "avg60=");
    if (p) {
        double v60 = strtod(p + 6, &end);
        if (end != p + 6 && v60 >= 0.0 && v60 <= 100.0 && avg60)
            *avg60 = (int64_t)(v60 * 100.0 + 0.5);
    }
    p = strstr(line, "avg300=");
    if (p) {
        double v300 = strtod(p + 7, &end);
        if (end != p + 7 && v300 >= 0.0 && v300 <= 100.0 && avg300)
            *avg300 = (int64_t)(v300 * 100.0 + 0.5);
    }
    return 0;
}

static int parse_psi(const char *path, struct mr_swap_backend *out)
{
    char text[1024];
    if (read_text(path, text, sizeof text) < 0) return -1;
    out->psi_some_avg10_centi = -1;
    out->psi_some_avg60_centi = -1;
    out->psi_some_avg300_centi = -1;
    out->psi_full_avg10_centi = -1;
    for (char *line = text; line && *line; ) {
        if (strncmp(line, "some ", 5) == 0) {
            parse_psi_line(line, &out->psi_some_avg10_centi,
                           &out->psi_some_avg60_centi,
                           &out->psi_some_avg300_centi);
        } else if (strncmp(line, "full ", 5) == 0) {
            parse_psi_line(line, &out->psi_full_avg10_centi, NULL, NULL);
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    out->psi_readable = out->psi_some_avg10_centi >= 0;
    return out->psi_readable ? 0 : -1;
}

static int parse_zram(const char *sys_root, const char *swaps_path,
                      struct mr_zram_info *z, struct mr_zram_pool *pool)
{
    char path[512], text[1024];
    memset(z, 0, sizeof *z);
    memset(pool, 0, sizeof *pool);
    if (mr_zram_pool_read(sys_root, swaps_path, pool) != 0 ||
        !pool->any_readable)
        return -1;
    const struct mr_zram_dev *dev = mr_zram_pool_find(pool, "zram0");
    if (dev == NULL || !dev->readable) {
        for (int i = 0; i < pool->count; i++) {
            if (pool->dev[i].readable) { dev = &pool->dev[i]; break; }
        }
    }
    if (dev == NULL || !dev->readable) return -1;
    const char *name = dev->name;
    snprintf(path, sizeof path, "%s/block/%s/disksize", sys_root, name);
    if (parse_u64_file(path, &z->disksize_bytes) != 0) return -1;
    z->present = 1;
    snprintf(path, sizeof path, "%s/block/%s/mm_stat", sys_root, name);
    if (read_text(path, text, sizeof text) < 0) return -1;
    unsigned long long orig = 0, compr = 0, used = 0, limit = 0, max_used = 0;
    unsigned long long same = 0, compacted = 0, huge = 0, huge_since = 0;
    if (sscanf(text, "%llu %llu %llu %llu %llu %llu %llu %llu %llu",
               &orig, &compr, &used, &limit, &max_used, &same, &compacted,
               &huge, &huge_since) < 5)
        return -1;
    z->orig_bytes = orig;
    z->compr_bytes = compr;
    z->used_bytes = used;
    z->limit_bytes = limit;
    z->max_used_bytes = max_used;
    z->same_pages = same;
    z->pages_compacted = compacted;
    z->huge_pages = huge;
    z->huge_pages_since = huge_since;
    snprintf(path, sizeof path, "%s/block/%s/io_stat", sys_root, name);
    if (read_text(path, text, sizeof text) < 0) return -1;
    unsigned long long fr = 0, fw = 0, inv = 0, nf = 0;
    if (sscanf(text, "%llu %llu %llu %llu", &fr, &fw, &inv, &nf) < 4)
        return -1;
    z->failed_reads = fr;
    z->failed_writes = fw;
    z->invalid_io = inv;
    z->notify_free = nf;
    snprintf(path, sizeof path, "%s/block/%s/bd_stat", sys_root, name);
    if (read_text(path, text, sizeof text) >= 0) {
        unsigned long long c = 0, r = 0, w = 0;
        if (sscanf(text, "%llu %llu %llu", &c, &r, &w) == 3) {
            z->bd_count = c;
            z->bd_reads = r;
            z->bd_writes = w;
        }
    }
    snprintf(path, sizeof path, "%s/block/%s/comp_algorithm", sys_root, name);
    if (read_text(path, text, sizeof text) >= 0) {
        char *lb = strchr(text, '[');
        char *rb = lb ? strchr(lb, ']') : NULL;
        if (lb && rb && rb > lb + 1) {
            size_t n = (size_t)(rb - lb - 1);
            if (n >= sizeof z->comp_algorithm) n = sizeof z->comp_algorithm - 1;
            memcpy(z->comp_algorithm, lb + 1, n);
            z->comp_algorithm[n] = '\0';
        } else {
            char *nl = strchr(text, '\n');
            if (nl) *nl = '\0';
            size_t n = strlen(text);
            if (n >= sizeof z->comp_algorithm) n = sizeof z->comp_algorithm - 1;
            memcpy(z->comp_algorithm, text, n);
            z->comp_algorithm[n] = '\0';
        }
    }
    snprintf(path, sizeof path, "%s/block/%s/backing_dev", sys_root, name);
    if (read_text(path, text, sizeof text) >= 0) {
        char *nl = strchr(text, '\n');
        if (nl) *nl = '\0';
        size_t n = strlen(text);
        if (n >= sizeof z->backing_dev) n = sizeof z->backing_dev - 1;
        memcpy(z->backing_dev, text, n);
        z->backing_dev[n] = '\0';
    }
    snprintf(path, sizeof path, "%s/block/%s/compressed_writeback", sys_root, name);
    uint64_t v = 0;
    if (parse_u64_file(path, &v) == 0) z->compressed_writeback = (int)v;
    snprintf(path, sizeof path, "%s/block/%s/initstate", sys_root, name);
    if (parse_u64_file(path, &v) == 0) z->initstate = (int)v;
    snprintf(path, sizeof path, "%s/block/%s/mem_limit", sys_root, name);
    if (parse_u64_file(path, &v) == 0) {
        z->mem_limit_readable = 1;
        if (z->limit_bytes == 0 && v > 0) z->limit_bytes = v;
    }
    snprintf(path, sizeof path, "%s/block/%s/queue/rotational", sys_root, name);
    if (parse_u64_file(path, &v) == 0) z->rotational = (int)v;
    snprintf(path, sizeof path, "%s/block/%s/queue/discard_max_bytes",
             sys_root, name);
    if (parse_u64_file(path, &v) == 0) z->discard_max_bytes = v;
    z->readable = 1;
    return 0;
}

static int parse_cgroup(const char *cgroup_dir, struct mr_swap_backend *out)
{
    if (!cgroup_dir || !cgroup_dir[0]) return 0;
    char path[512], text[16384];
    snprintf(path, sizeof path, "%s/memory.swap.current", cgroup_dir);
    if (parse_u64_file(path, &out->cg_swap_current_bytes) != 0) return -1;
    snprintf(path, sizeof path, "%s/memory.swap.max", cgroup_dir);
    if (read_text(path, text, sizeof text) < 0) return -1;
    if (strncmp(text, "max", 3) == 0) {
        out->cg_swap_max_unlimited = 1;
        out->cg_swap_max_bytes = UINT64_MAX;
    } else {
        char *end = NULL;
        unsigned long long v = strtoull(text, &end, 10);
        if (end == text) return -1;
        out->cg_swap_max_bytes = (uint64_t)v;
    }
    snprintf(path, sizeof path, "%s/memory.swap.events", cgroup_dir);
    if (read_text(path, text, sizeof text) < 0) return -1;
    for (char *line = text; line && *line; ) {
        char key[32];
        unsigned long long v = 0;
        if (sscanf(line, "%31s %llu", key, &v) == 2) {
            if (!strcmp(key, "high")) out->cg_swap_events_high = v;
            else if (!strcmp(key, "max")) out->cg_swap_events_max = v;
            else if (!strcmp(key, "fail")) out->cg_swap_events_fail = v;
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    snprintf(path, sizeof path, "%s/memory.stat", cgroup_dir);
    if (read_text(path, text, sizeof text) < 0) return -1;
    int have_anon = 0;
    for (char *line = text; line && *line; ) {
        char key[64];
        unsigned long long v = 0;
        if (sscanf(line, "%63s %llu", key, &v) == 2) {
            if (!strcmp(key, "anon")) { out->cg_anon_bytes = v; have_anon = 1; }
            else if (!strcmp(key, "inactive_anon")) out->cg_inactive_anon_bytes = v;
            else if (!strcmp(key, "active_anon")) out->cg_active_anon_bytes = v;
            else if (!strcmp(key, "swapcached")) out->cg_swapcached_bytes = v;
            else if (!strcmp(key, "workingset_refault_anon")) out->cg_workingset_refault_anon = v;
            else if (!strcmp(key, "workingset_activate_anon")) out->cg_workingset_activate_anon = v;
            else if (!strcmp(key, "workingset_restore_anon")) out->cg_workingset_restore_anon = v;
            else if (!strcmp(key, "pgscan")) out->cg_pgscan = v;
            else if (!strcmp(key, "pgsteal")) out->cg_pgsteal = v;
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    out->cgroup_readable = have_anon;
    return out->cgroup_readable ? 0 : -1;
}

void mr_swap_backend_config_default(struct mr_swap_backend_config *cfg)
{
    if (!cfg) return;
    memset(cfg, 0, sizeof *cfg);
    cfg->min_window_ms = 100;
    cfg->min_compression_ratio_centi = 120;
    cfg->disk_swap_activity_limit_pages_per_s = 2000;
    cfg->psi_stop_centi = 1200;
    cfg->zram_reserve_bytes = 256ull * MIB;
}

int mr_swap_backend_read(struct mr_swap_backend *out, const char *proc_root,
                         const char *sys_root, const char *cgroup_dir)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->t_ms = now_ms();
    out->psi_some_avg10_centi = -1;
    out->psi_some_avg60_centi = -1;
    out->psi_some_avg300_centi = -1;
    out->psi_full_avg10_centi = -1;
    const char *proc = (proc_root && proc_root[0]) ? proc_root : "/proc";
    const char *sys = (sys_root && sys_root[0]) ? sys_root : "/sys";
    char path[512], swaps_path[512];
    snprintf(swaps_path, sizeof swaps_path, "%s/swaps", proc);
    parse_swaps(swaps_path, out);
    snprintf(path, sizeof path, "%s/meminfo", proc);
    parse_meminfo(path, out);
    snprintf(path, sizeof path, "%s/vmstat", proc);
    parse_vmstat(path, out);
    snprintf(path, sizeof path, "%s/pressure/memory", proc);
    parse_psi(path, out);
    parse_zram(sys, swaps_path, &out->zram, &out->pool);
    if (cgroup_dir && cgroup_dir[0]) parse_cgroup(cgroup_dir, out);
    if (out->pool.healthy_swap_count > 0) {
        out->zram_logical_free_bytes = (uint64_t)out->pool.healthy_room_logical;
        out->zram_physical_used_bytes = (uint64_t)out->pool.total_used;
        out->zram_limit_unlimited = out->pool.healthy_unlimited;
        out->zram_physical_headroom_bytes =
            (uint64_t)out->pool.healthy_room_physical;
        out->zram_ratio_orig_to_compr =
            out->pool.healthy_swap_compr > 0
                ? (double)out->pool.healthy_swap_orig / (double)out->pool.healthy_swap_compr
                : 0.0;
        out->zram_ratio_orig_to_used =
            out->pool.healthy_swap_used > 0
                ? (double)out->pool.healthy_swap_orig / (double)out->pool.healthy_swap_used
                : 0.0;
    } else {
        out->zram_logical_free_bytes =
            out->zram.disksize_bytes > out->zram.orig_bytes
                ? out->zram.disksize_bytes - out->zram.orig_bytes : 0;
        out->zram_physical_used_bytes = out->zram.used_bytes;
        out->zram_limit_unlimited = out->zram.limit_bytes == 0;
        out->zram_physical_headroom_bytes =
            out->zram_limit_unlimited ? 0
                : (out->zram.limit_bytes > out->zram.used_bytes
                       ? out->zram.limit_bytes - out->zram.used_bytes : 0);
        out->zram_ratio_orig_to_compr =
            out->zram.compr_bytes > 0
                ? (double)out->zram.orig_bytes / (double)out->zram.compr_bytes : 0.0;
        out->zram_ratio_orig_to_used =
            out->zram.used_bytes > 0
                ? (double)out->zram.orig_bytes / (double)out->zram.used_bytes : 0.0;
    }
    out->fail_closed = 0;
    if (!out->swaps_readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "swaps_unreadable");
    } else if (out->device_count == 0) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "no_swap_devices");
    } else if (!out->meminfo_readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "meminfo_unreadable");
    } else if (!out->vmstat_readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "vmstat_unreadable");
    } else if (!out->psi_readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "psi_unreadable");
    } else if (!out->zram.readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "zram_unreadable");
    } else if (cgroup_dir && cgroup_dir[0] && !out->cgroup_readable) {
        out->fail_closed = 1;
        snprintf(out->reason, sizeof out->reason, "cgroup_unreadable");
    } else {
        snprintf(out->reason, sizeof out->reason, "ok");
    }
    return out->fail_closed ? -1 : 0;
}

static int64_t rate_per_s(int64_t delta, int64_t window_ms)
{
    if (window_ms <= 0) return 0;
    return (int64_t)((double)delta * 1000.0 / (double)window_ms);
}

int mr_swap_backend_assess(const struct mr_swap_backend *before,
                           const struct mr_swap_backend *after,
                           const struct mr_swap_backend_config *cfg,
                           struct mr_swap_backend_assessment *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->risk = MR_SWAP_RISK_UNKNOWN;
    out->backend_observed = MR_SWAP_BACKEND_UNKNOWN;
    out->fail_closed = 1;
    out->valid = 0;
    struct mr_swap_backend_config local;
    if (!cfg) {
        mr_swap_backend_config_default(&local);
        cfg = &local;
    }
    if (!before || !after) {
        snprintf(out->reason, sizeof out->reason, "null_snapshot");
        return -1;
    }
    if (before->fail_closed || after->fail_closed) {
        snprintf(out->reason, sizeof out->reason, "telemetry_missing");
        return -1;
    }
    int64_t window = after->t_ms - before->t_ms;
    out->window_ms = window;
    if (window <= 0 || window < (int64_t)cfg->min_window_ms) {
        snprintf(out->reason, sizeof out->reason, "invalid_window");
        return -1;
    }
    /* Only the kernel's cumulative swap counters are monotonic.  zram
     * mm_stat and /proc/swaps "Used" are live occupancy: they legitimately
     * shrink when pages are swapped in or freed, so a negative occupancy
     * delta is a signed observation, not a counter reset. */
    if (after->pswpout_pages < before->pswpout_pages ||
        after->pswpin_pages < before->pswpin_pages) {
        snprintf(out->reason, sizeof out->reason, "counter_reset");
        return -1;
    }
    out->pswpout_delta_pages =
        (int64_t)(after->pswpout_pages - before->pswpout_pages);
    out->pswpin_delta_pages =
        (int64_t)(after->pswpin_pages - before->pswpin_pages);
    out->pswpout_pages_per_s = rate_per_s(out->pswpout_delta_pages, window);
    out->pswpin_pages_per_s = rate_per_s(out->pswpin_delta_pages, window);
    int use_pool = before->pool.any_readable && after->pool.any_readable;
    out->zram_orig_delta_bytes = use_pool
        ? (int64_t)(after->pool.total_orig - before->pool.total_orig)
        : (int64_t)(after->zram.orig_bytes - before->zram.orig_bytes);
    out->zram_compr_delta_bytes = use_pool
        ? (int64_t)(after->pool.total_compr - before->pool.total_compr)
        : (int64_t)(after->zram.compr_bytes - before->zram.compr_bytes);
    out->zram_used_delta_bytes = use_pool
        ? (int64_t)(after->pool.total_used - before->pool.total_used)
        : (int64_t)(after->zram.used_bytes - before->zram.used_bytes);
    out->zram_swap_used_delta_bytes =
        (int64_t)(after->zram_swap_used_bytes - before->zram_swap_used_bytes);
    out->disk_swap_used_delta_bytes =
        (int64_t)(after->disk_swap_used_bytes - before->disk_swap_used_bytes);
    out->mem_available_delta_bytes =
        (int64_t)after->mem_available_bytes - (int64_t)before->mem_available_bytes;
    out->psi_some_avg10_centi = after->psi_some_avg10_centi;
    out->cgroup_observed = before->cgroup_readable && after->cgroup_readable;
    out->cg_swap_current_delta_bytes =
        out->cgroup_observed
            ? (int64_t)after->cg_swap_current_bytes -
                  (int64_t)before->cg_swap_current_bytes
            : 0;
    out->zram_receiving = out->zram_orig_delta_bytes > 0 ||
                          out->zram_used_delta_bytes > 0 ||
                          out->zram_swap_used_delta_bytes > 0;
    out->disk_swap_receiving = out->disk_swap_used_delta_bytes > 0;
    if (out->zram_receiving && out->disk_swap_receiving)
        out->backend_observed = MR_SWAP_BACKEND_MIXED;
    else if (out->zram_receiving)
        out->backend_observed = MR_SWAP_BACKEND_ZRAM;
    else if (out->disk_swap_receiving)
        out->backend_observed = MR_SWAP_BACKEND_DISK;
    else
        out->backend_observed = MR_SWAP_BACKEND_NONE;
    out->zram_logical_free_bytes = (int64_t)after->zram_logical_free_bytes;
    out->zram_physical_used_bytes = (int64_t)after->zram_physical_used_bytes;
    out->zram_physical_headroom_bytes =
        (int64_t)after->zram_physical_headroom_bytes;
    out->zram_limit_unlimited = after->zram_limit_unlimited;
    out->zram_ratio_orig_to_compr = after->zram_ratio_orig_to_compr;
    out->zram_ratio_orig_to_used = after->zram_ratio_orig_to_used;
    if (out->zram_orig_delta_bytes > 0 && out->zram_used_delta_bytes > 0)
        out->zram_marginal_ratio_orig_to_used =
            (double)out->zram_orig_delta_bytes /
            (double)out->zram_used_delta_bytes;
    if (out->zram_orig_delta_bytes > 0 && out->zram_compr_delta_bytes > 0)
        out->zram_marginal_ratio_orig_to_compr =
            (double)out->zram_orig_delta_bytes /
            (double)out->zram_compr_delta_bytes;
    int zram_failed_grew =
        after->pool.total_failed_writes > before->pool.total_failed_writes ||
        after->pool.total_failed_reads > before->pool.total_failed_reads;
    out->zram_healthy =
        !zram_failed_grew &&
        after->pool.healthy_swap_count > 0 && after->pool.unhealthy_swap_count == 0 &&
        after->zram_ratio_orig_to_compr * 100.0 >=
            (double)cfg->min_compression_ratio_centi &&
        (after->zram_limit_unlimited ||
         after->zram_physical_headroom_bytes > cfg->zram_reserve_bytes) &&
        after->zram_logical_free_bytes > 0;
    if (out->backend_observed == MR_SWAP_BACKEND_NONE) {
        snprintf(out->reason, sizeof out->reason, "no_swap_activity_observed");
        return -1;
    }
    if (out->psi_some_avg10_centi >= (int64_t)cfg->psi_stop_centi) {
        out->risk = MR_SWAP_RISK_HIGH;
        snprintf(out->reason, sizeof out->reason, "psi_high");
    } else if (out->pswpout_pages_per_s >
               (int64_t)cfg->disk_swap_activity_limit_pages_per_s) {
        out->risk = MR_SWAP_RISK_HIGH;
        snprintf(out->reason, sizeof out->reason, "disk_swap_active");
    } else if (out->backend_observed == MR_SWAP_BACKEND_DISK) {
        out->risk = MR_SWAP_RISK_HIGH;
        snprintf(out->reason, sizeof out->reason, "disk_backend_observed");
    } else if (!out->zram_healthy) {
        out->risk = MR_SWAP_RISK_HIGH;
        snprintf(out->reason, sizeof out->reason, "zram_unhealthy");
    } else if (out->backend_observed == MR_SWAP_BACKEND_MIXED) {
        out->risk = MR_SWAP_RISK_MEDIUM;
        snprintf(out->reason, sizeof out->reason, "mixed_backend_observed");
    } else if (out->pswpout_pages_per_s >
               (int64_t)cfg->disk_swap_activity_limit_pages_per_s / 2) {
        out->risk = MR_SWAP_RISK_MEDIUM;
        snprintf(out->reason, sizeof out->reason, "disk_swap_activity_elevated");
    } else {
        out->risk = MR_SWAP_RISK_LOW;
        snprintf(out->reason, sizeof out->reason, "zram_backend_observed");
    }
    /* Observation semantics only: ZRAM received new swap and disk swap did
     * not grow in this window, with healthy zram and LOW risk.  This is not
     * a causal guarantee that a particular scope's pages went to ZRAM; the
     * cgroup swap-current delta is reported separately. */
    out->zram_only_observed =
        out->backend_observed == MR_SWAP_BACKEND_ZRAM &&
        out->zram_receiving && !out->disk_swap_receiving &&
        out->zram_healthy && out->risk == MR_SWAP_RISK_LOW;
    out->fail_closed = 0;
    out->valid = 1;
    return 0;
}

const char *mr_swap_kind_name(enum mr_swap_kind kind)
{
    switch (kind) {
    case MR_SWAP_KIND_ZRAM: return "zram";
    case MR_SWAP_KIND_DISK: return "disk";
    default: return "unknown";
    }
}

const char *mr_swap_backend_name(enum mr_swap_backend_observed backend)
{
    switch (backend) {
    case MR_SWAP_BACKEND_ZRAM: return "zram";
    case MR_SWAP_BACKEND_DISK: return "disk";
    case MR_SWAP_BACKEND_MIXED: return "mixed";
    case MR_SWAP_BACKEND_NONE: return "none";
    default: return "unknown";
    }
}

const char *mr_swap_risk_name(enum mr_swap_risk risk)
{
    switch (risk) {
    case MR_SWAP_RISK_LOW: return "low";
    case MR_SWAP_RISK_MEDIUM: return "medium";
    case MR_SWAP_RISK_HIGH: return "high";
    default: return "unknown";
    }
}
