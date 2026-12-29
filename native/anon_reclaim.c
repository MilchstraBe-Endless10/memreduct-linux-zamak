/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12/R13: per-scope anonymous reclaim via cgroup v2 memory.reclaim with
 * swappiness > 0.  See native/anon_reclaim.h for the R13 safety contract.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "anon_reclaim.h"
#include "zram_stats.h"

#define MIB (1024ull * 1024ull)

static int64_t anon_page_size(void)
{
    long v = sysconf(_SC_PAGESIZE);
    return v > 0 ? (int64_t)v : 4096;
}

static mr_anon_write_hook g_hook;
static int g_hook_errno;
static mr_anon_preflight_hook g_preflight_hook;

void mr_anon_set_write_hook(mr_anon_write_hook hook) { g_hook = hook; }
void mr_anon_test_set_write_errno(int err) { g_hook_errno = err; }
void mr_anon_set_preflight_hook(mr_anon_preflight_hook hook)
{
    g_preflight_hook = hook;
}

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

static int64_t parse_meminfo_bytes(const char *path, const char *key)
{
    char text[8192];
    if (read_text(path, text, sizeof text) < 0) return -1;
    size_t n = strlen(key);
    for (char *line = text; line && *line; ) {
        if (strncmp(line, key, n) == 0 && line[n] == ':') {
            const char *p = line + n + 1;
            while (*p == ' ' || *p == '\t') p++;
            int64_t v = 0;
            int digits = 0;
            while (*p >= '0' && *p <= '9') {
                v = v * 10 + (*p - '0');
                p++;
                digits++;
            }
            return digits > 0 ? v * 1024 : -1;
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return -1;
}

static int64_t parse_psi_some_centi(const char *path)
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
    return (int64_t)(v * 100.0 + 0.5);
}

static int parse_vmstat_swap(const char *path, int64_t *in_pages,
                             int64_t *out_pages)
{
    if (in_pages) *in_pages = -1;
    if (out_pages) *out_pages = -1;
    char text[16384];
    if (read_text(path, text, sizeof text) < 0) return -1;
    int64_t in = -1, out = -1;
    for (char *line = text; line && *line; ) {
        if (strncmp(line, "pswpin ", 7) == 0) in = strtoll(line + 7, NULL, 10);
        else if (strncmp(line, "pswpout ", 8) == 0) out = strtoll(line + 8, NULL, 10);
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    if (in < 0 || out < 0) return -1;
    if (in_pages) *in_pages = in;
    if (out_pages) *out_pages = out;
    return 0;
}

struct zram_stats {
    int64_t orig;
    int64_t compr;
    int64_t used;
    int64_t limit;
    int64_t max_used;
    int64_t failed_reads;
    int64_t failed_writes;
};

static int parse_zram(const char *path, struct zram_stats *out)
{
    out->orig = out->compr = out->used = out->limit = out->max_used = -1;
    out->failed_reads = out->failed_writes = -1;
    char text[512];
    if (read_text(path, text, sizeof text) < 0) return -1;
    long long orig = -1, compr = -1, used = -1, limit = -1, max_used = -1;
    int n = sscanf(text, "%lld %lld %lld %lld %lld", &orig, &compr, &used,
                   &limit, &max_used);
    if (n < 5 || orig < 0 || compr < 0 || used < 0 || limit < 0 ||
        max_used < 0)
        return -1;
    out->orig = orig;
    out->compr = compr;
    out->used = used;
    out->limit = limit;
    out->max_used = max_used;
    char io_path[512];
    const char *suffix = strstr(path, "mm_stat");
    if (!suffix || (size_t)(suffix - path) + 8 >= sizeof io_path) return -1;
    size_t prefix = (size_t)(suffix - path);
    memcpy(io_path, path, prefix);
    memcpy(io_path + prefix, "io_stat", 8);
    if (read_text(io_path, text, sizeof text) < 0) return -1;
    long long fr = -1, fw = -1, inv = -1, nf = -1;
    if (sscanf(text, "%lld %lld %lld %lld", &fr, &fw, &inv, &nf) < 4 ||
        fr < 0 || fw < 0)
        return -1;
    out->failed_reads = fr;
    out->failed_writes = fw;
    return 0;
}

static int64_t parse_u64_file(const char *path)
{
    char text[64];
    if (read_text(path, text, sizeof text) < 0) return -1;
    char *end = NULL;
    errno = 0;
    unsigned long long v = strtoull(text, &end, 10);
    if (end == text || errno != 0) return -1;
    return (int64_t)v;
}

/* Build a one-device pool from the explicit paths the R12/R13 harnesses pass.
 * Production paths live under /sys/block/zramN and use the multi-device
 * reader below; the explicit-path form keeps every existing fixture working. */
static int anon_pool_from_single(const char *mm_path, const char *ds_path,
                                 struct mr_zram_pool *pool)
{
    memset(pool, 0, sizeof *pool);
    struct zram_stats z;
    if (parse_zram(mm_path, &z) != 0) return -1;
    int64_t disksize = parse_u64_file(ds_path);
    if (disksize < 0) return -1;
    struct mr_zram_dev *d = &pool->dev[0];
    snprintf(d->name, sizeof d->name, "zram0");
    d->present = 1;
    d->readable = 1;
    d->disksize = disksize;
    d->orig = z.orig;
    d->compr = z.compr;
    d->used = z.used;
    d->limit = z.limit;
    d->max_used = z.max_used;
    d->failed_reads = z.failed_reads;
    d->failed_writes = z.failed_writes;
    d->in_swaps = 1;
    d->healthy = (d->disksize > 0 && d->failed_reads == 0) ? 1 : 0;
    d->degraded = (d->failed_reads > 0 || d->failed_writes > 0) ? 1 : 0;
    if (d->orig > 0 && d->compr > 0)
        d->ratio_centi = d->orig * 100 / d->compr;
    pool->count = 1;
    mr_zram_pool_summarize(pool);
    return 0;
}

static int anon_pool_read(const struct mr_anon_config *cfg,
                          struct mr_zram_pool *pool)
{
    if (cfg->zram_sys_root != NULL && cfg->zram_sys_root[0] != '\0') {
        if (mr_zram_pool_read(cfg->zram_sys_root, cfg->swaps_path, pool) == 0 &&
            pool->any_readable)
            return 0;
        return -1;
    }
    const char *mm = cfg->zram_mm_stat_path ? cfg->zram_mm_stat_path
                                            : "/sys/block/zram0/mm_stat";
    const char *ds = cfg->zram_disksize_path ? cfg->zram_disksize_path
                                             : "/sys/block/zram0/disksize";
    const char *block = strstr(mm, "/block/");
    if (block != NULL) {
        char sys_root[512];
        size_t n = (size_t)(block - mm);
        if (n > 0 && n < sizeof sys_root) {
            memcpy(sys_root, mm, n);
            sys_root[n] = '\0';
            if (mr_zram_pool_read(sys_root, cfg->swaps_path, pool) == 0)
                return 0;
            return -1;
        }
    }
    if (anon_pool_from_single(mm, ds, pool) != 0) return -1;
    (void)mr_zram_pool_parse_swaps(cfg->swaps_path, pool);
    mr_zram_pool_summarize(pool);
    return 0;
}

struct swaps_stats {
    int readable;
    int count;
    int64_t zram_used;
    int64_t zram_size;
    int64_t disk_used;
    int64_t disk_size;
};

static int parse_swaps(const char *path, struct swaps_stats *out)
{
    memset(out, 0, sizeof *out);
    out->zram_used = out->zram_size = out->disk_used = out->disk_size = -1;
    char text[8192];
    if (read_text(path, text, sizeof text) < 0) return -1;
    char *line = strchr(text, '\n');
    if (!line) return -1;
    line++;
    int64_t zram_used = 0, zram_size = 0, disk_used = 0, disk_size = 0;
    int count = 0;
    while (line && *line) {
        char name[128], type[16];
        unsigned long long size_kb = 0, used_kb = 0;
        int prio = 0;
        if (sscanf(line, "%127s %15s %llu %llu %d", name, type, &size_kb,
                   &used_kb, &prio) == 5) {
            count++;
            const char *base = strrchr(name, '/');
            base = base ? base + 1 : name;
            if (mr_zram_name_is_device(base)) {
                zram_size += (int64_t)size_kb * 1024;
                zram_used += (int64_t)used_kb * 1024;
            } else {
                disk_size += (int64_t)size_kb * 1024;
                disk_used += (int64_t)used_kb * 1024;
            }
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    if (count == 0) return -1;
    out->readable = 1;
    out->count = count;
    out->zram_used = zram_used;
    out->zram_size = zram_size;
    out->disk_used = disk_used;
    out->disk_size = disk_size;
    return 0;
}

struct scope_stats {
    int64_t anon;
    int64_t file;
    int64_t inactive_anon;
    int64_t active_anon;
    int64_t refault_anon_pages;
    int64_t pgmajfault;
};

static int read_scope_stats(int scope_fd, struct scope_stats *out)
{
    memset(out, 0, sizeof *out);
    out->anon = out->file = out->inactive_anon = out->active_anon = -1;
    out->refault_anon_pages = out->pgmajfault = -1;
    int fd = openat(scope_fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != geteuid()) {
        close(fd);
        return -1;
    }
    char text[8192];
    ssize_t got = read(fd, text, sizeof text - 1);
    close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    int found = 0;
    for (char *line = text; line && *line; ) {
        char key[64];
        long long v = 0;
        if (sscanf(line, "%63s %lld", key, &v) == 2) {
            if (!strcmp(key, "anon")) { out->anon = v; found = 1; }
            else if (!strcmp(key, "file")) out->file = v;
            else if (!strcmp(key, "inactive_anon")) out->inactive_anon = v;
            else if (!strcmp(key, "active_anon")) out->active_anon = v;
            else if (!strcmp(key, "workingset_refault_anon"))
                out->refault_anon_pages = v;
            else if (!strcmp(key, "pgmajfault")) out->pgmajfault = v;
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return found ? 0 : -1;
}

static int read_scope_swap_current(int scope_fd, int64_t *out)
{
    if (!out) return -1;
    *out = -1;
    int fd = openat(scope_fd, "memory.swap.current",
                    O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != geteuid()) {
        close(fd);
        return -1;
    }
    char text[64];
    ssize_t got = read(fd, text, sizeof text - 1);
    close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    char *end = NULL;
    errno = 0;
    unsigned long long v = strtoull(text, &end, 10);
    if (end == text || errno != 0) return -1;
    *out = (int64_t)v;
    return 0;
}

static int check_scope_identity(int scope_fd)
{
    struct stat st;
    if (fstat(scope_fd, &st) != 0 || !S_ISDIR(st.st_mode) ||
        st.st_uid != geteuid())
        return -1;
    if (fstatat(scope_fd, "memory.reclaim", &st, AT_SYMLINK_NOFOLLOW) != 0 ||
        !S_ISREG(st.st_mode) || st.st_uid != geteuid())
        return -1;
    if (fstatat(scope_fd, "memory.stat", &st, AT_SYMLINK_NOFOLLOW) != 0 ||
        !S_ISREG(st.st_mode) || st.st_uid != geteuid())
        return -1;
    return 0;
}

static int write_reclaim(int scope_fd, uint64_t bytes, int32_t swappiness,
                         int *err_out)
{
    *err_out = 0;
    int fd = openat(scope_fd, "memory.reclaim",
                    O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        *err_out = errno;
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_uid != geteuid()) {
        close(fd);
        *err_out = EACCES;
        return -1;
    }
    char value[64];
    int length = snprintf(value, sizeof value, "%llu swappiness=%d",
                          (unsigned long long)bytes, (int)swappiness);
    if (length <= 0 || (size_t)length >= sizeof value) {
        close(fd);
        *err_out = EINVAL;
        return -1;
    }
    errno = 0;
    ssize_t wrote = g_hook ? g_hook(fd, value, (unsigned long)length)
                           : write(fd, value, (size_t)length);
    int saved = errno;
    close(fd);
    if (wrote != (ssize_t)length) {
        if (wrote < 0) {
            *err_out = (g_hook && g_hook_errno) ? g_hook_errno : saved;
        } else {
            *err_out = EIO;
        }
        return -1;
    }
    return 0;
}

void mr_anon_config_default(struct mr_anon_config *cfg)
{
    if (!cfg) return;
    memset(cfg, 0, sizeof *cfg);
    cfg->budget_bytes = 256ull * MIB;
    cfg->batch_bytes = 32ull * MIB;
    cfg->max_batches = 64;
    cfg->swappiness = 200;
    cfg->psi_stop_centi = 1200;          /* 12% absolute some avg10 */
    cfg->psi_rise_stop_centi = 800;      /* +8 points over baseline */
    cfg->min_compression_ratio_centi = 120; /* 1.20:1 minimum */
    cfg->zram_room_reserve_bytes = 256ull * MIB;
    cfg->refault_limit_bytes = 32ull * MIB;
    cfg->swap_io_limit_pages_per_s = 20000;
    cfg->min_scope_anon_bytes = 16ull * MIB;
    cfg->anon_fraction_percent = 50;
    cfg->batch_pause_ms = 50;
    cfg->disk_swap_activity_limit_pages_per_s = 2000;
    cfg->preflight_window_ms = 200;
    cfg->min_preflight_window_ms = 100;
    cfg->medium_risk_budget_percent = 50;
    cfg->zram_mm_stat_path = "/sys/block/zram0/mm_stat";
    cfg->zram_disksize_path = "/sys/block/zram0/disksize";
    cfg->meminfo_path = "/proc/meminfo";
    cfg->psi_path = "/proc/pressure/memory";
    cfg->vmstat_path = "/proc/vmstat";
    cfg->swaps_path = "/proc/swaps";
    cfg->allow_idle_preflight = 0;
    cfg->use_inactive_anon_cap = 0;
    cfg->zram_sys_root = NULL;
}

static void set_refused(struct mr_anon_result *out, int64_t stop)
{
    out->status = MR_ANON_REFUSED;
    out->stop = stop;
}

int mr_anon_scope_name_valid(const char *name)
{
    if (!name || !name[0]) return 0;
    size_t n = strlen(name);
    if (n >= 128 || n <= 10) return 0;
    if (strncmp(name, "app-", 4) != 0) return 0;
    if (strcmp(name + n - 6, ".scope") != 0) return 0;
    if (strstr(name, "..")) return 0;
    for (size_t i = 0; i < n; i++) {
        char c = name[i];
        int ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                 (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.';
        if (!ok) return 0;
    }
    return 1;
}

int mr_anon_scope_path_valid(const char *path, unsigned long uid)
{
    if (!path || !path[0] || strstr(path, "..")) return 0;
    char prefix[160];
    int n = snprintf(prefix, sizeof prefix,
                     "/user.slice/user-%lu.slice/user@%lu.service/app.slice/",
                     uid, uid);
    if (n <= 0 || (size_t)n >= sizeof prefix) return 0;
    const char *p = strstr(path, prefix);
    if (!p) return 0;
    const char *name = p + n;
    if (strchr(name, '/')) return 0;
    return mr_anon_scope_name_valid(name);
}

int mr_anon_preflight_evaluate(struct mr_anon_preflight *pf,
                               const struct mr_anon_config *cfg)
{
    if (!pf) return -1;
    pf->backend_observed = MR_ANON_BACKEND_UNKNOWN;
    pf->risk = MR_ANON_RISK_UNKNOWN;
    pf->pswpout_pages_per_s = 0;
    pf->reason[0] = '\0';
    struct mr_anon_config local;
    if (!cfg) {
        mr_anon_config_default(&local);
        cfg = &local;
    }
    if (pf->window_ms <= 0 ||
        pf->window_ms < (int64_t)cfg->min_preflight_window_ms) {
        pf->valid = 0;
        snprintf(pf->reason, sizeof pf->reason, "invalid_window");
        return -1;
    }
    /* Only the cumulative swap counters are monotonic; zram mm_stat and
     * /proc/swaps "Used" are live occupancy and may shrink on swap-in. */
    if (pf->pswpout_delta_pages < 0 || pf->pswpin_delta_pages < 0) {
        pf->valid = 0;
        snprintf(pf->reason, sizeof pf->reason, "counter_reset");
        return -1;
    }
    pf->valid = 1;
    pf->pswpout_pages_per_s =
        (int64_t)((double)pf->pswpout_delta_pages * 1000.0 /
                  (double)pf->window_ms);
    int zram_receiving = pf->zram_orig_delta_bytes > 0 ||
                         pf->zram_used_delta_bytes > 0 ||
                         pf->zram_swap_used_delta_bytes > 0;
    int disk_receiving = pf->disk_swap_used_delta_bytes > 0;
    if (zram_receiving && disk_receiving)
        pf->backend_observed = MR_ANON_BACKEND_MIXED;
    else if (zram_receiving)
        pf->backend_observed = MR_ANON_BACKEND_ZRAM;
    else if (disk_receiving)
        pf->backend_observed = MR_ANON_BACKEND_DISK;
    else
        pf->backend_observed = MR_ANON_BACKEND_NONE;
    if (pf->zram_failed_writes_delta > 0 || pf->zram_unhealthy_grew) {
        pf->risk = MR_ANON_RISK_HIGH;
        snprintf(pf->reason, sizeof pf->reason, "zram_unhealthy");
        return 0;
    }
    if (pf->backend_observed == MR_ANON_BACKEND_NONE) {
        if (cfg->allow_idle_preflight && pf->zram_healthy) {
            pf->risk = MR_ANON_RISK_LOW;
            snprintf(pf->reason, sizeof pf->reason,
                     "zram_ready_no_swap_activity");
        } else {
            pf->risk = MR_ANON_RISK_UNKNOWN;
            snprintf(pf->reason, sizeof pf->reason,
                     "no_swap_activity_observed");
        }
        return 0;
    }
    if (pf->psi_some_avg10_centi >= (int64_t)cfg->psi_stop_centi) {
        pf->risk = MR_ANON_RISK_HIGH;
        snprintf(pf->reason, sizeof pf->reason, "psi_high");
    } else if (pf->pswpout_pages_per_s >
               (int64_t)cfg->disk_swap_activity_limit_pages_per_s) {
        pf->risk = MR_ANON_RISK_HIGH;
        snprintf(pf->reason, sizeof pf->reason, "disk_swap_active");
    } else if (pf->backend_observed == MR_ANON_BACKEND_DISK) {
        pf->risk = MR_ANON_RISK_HIGH;
        snprintf(pf->reason, sizeof pf->reason, "disk_backend_observed");
    } else if (!pf->zram_healthy) {
        pf->risk = MR_ANON_RISK_HIGH;
        snprintf(pf->reason, sizeof pf->reason, "zram_unhealthy");
    } else if (pf->backend_observed == MR_ANON_BACKEND_MIXED) {
        pf->risk = MR_ANON_RISK_MEDIUM;
        snprintf(pf->reason, sizeof pf->reason, "mixed_backend_observed");
    } else if (pf->pswpout_pages_per_s >
               (int64_t)cfg->disk_swap_activity_limit_pages_per_s / 2) {
        pf->risk = MR_ANON_RISK_MEDIUM;
        snprintf(pf->reason, sizeof pf->reason, "disk_swap_activity_elevated");
    } else {
        pf->risk = MR_ANON_RISK_LOW;
        snprintf(pf->reason, sizeof pf->reason, "zram_backend_observed");
    }
    return 0;
}

static void fill_preflight_from_reads(struct mr_anon_preflight *pf,
                                      const struct mr_zram_pool *z0,
                                      const struct mr_zram_pool *z1,
                                      const struct swaps_stats *s0,
                                      const struct swaps_stats *s1,
                                      int64_t in0, int64_t out0,
                                      int64_t in1, int64_t out1,
                                      int64_t scope_swap0, int64_t scope_swap1,
                                      int64_t psi1, int64_t window_ms,
                                      int zram_healthy)
{
    memset(pf, 0, sizeof *pf);
    struct mr_zram_delta zd;
    mr_zram_pool_delta(z0, z1, &zd);
    pf->window_ms = window_ms;
    pf->pswpout_delta_pages = out1 - out0;
    pf->pswpin_delta_pages = in1 - in0;
    pf->zram_orig_delta_bytes = zd.orig;
    pf->zram_used_delta_bytes = zd.used;
    pf->zram_swap_used_delta_bytes = s1->zram_used - s0->zram_used;
    pf->disk_swap_used_delta_bytes = s1->disk_used - s0->disk_used;
    pf->scope_swap_current_delta_bytes = scope_swap1 - scope_swap0;
    pf->psi_some_avg10_centi = psi1;
    pf->zram_healthy = zram_healthy;
    pf->zram_failed_writes_delta = zd.failed_writes;
    pf->zram_unhealthy_grew = zd.unhealthy_grew;
}

int mr_anon_reclaim_run(int scope_fd, const struct mr_anon_config *cfg,
                        struct mr_anon_result *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof *out);
    out->status = MR_ANON_REFUSED;
    out->stop = MR_ANON_STOP_NONE;
    out->scope_anon_before = out->scope_anon_after = -1;
    out->scope_file_before = out->scope_file_after = -1;
    out->scope_inactive_anon_before = out->scope_inactive_anon_after = -1;
    out->scope_anon_drop_bytes = out->scope_file_drop_bytes = -1;
    out->zram_orig_before = out->zram_orig_after = -1;
    out->zram_compr_before = out->zram_compr_after = -1;
    out->zram_used_before = out->zram_used_after = -1;
    out->zram_orig_delta_bytes = out->zram_compr_delta_bytes = -1;
    out->zram_used_delta_bytes = -1;
    out->zram_swap_used_before = out->zram_swap_used_after = -1;
    out->zram_swap_used_delta_bytes = -1;
    out->disk_swap_used_before = out->disk_swap_used_after = -1;
    out->disk_swap_used_delta_bytes = -1;
    out->scope_swap_current_before = out->scope_swap_current_after = -1;
    out->scope_swap_current_delta_bytes = -1;
    out->mem_available_before = out->mem_available_after = -1;
    out->mem_available_delta_bytes = -1;
    out->psi_before_centi = out->psi_after_centi = out->psi_peak_centi = -1;
    out->refault_anon_delta_bytes = -1;
    out->swap_in_pages = out->swap_out_pages = -1;
    out->swap_out_pages_per_s = -1;
    out->scope_local_net_observation_bytes = -1;
    out->preflight_pswpout_pages_per_s = -1;
    out->preflight_disk_swap_delta_bytes = -1;
    out->preflight_zram_delta_bytes = -1;
    out->preflight_scope_swap_delta_bytes = -1;
    out->preflight_window_ms = -1;
    out->backend_observed = MR_ANON_BACKEND_UNKNOWN;
    out->backend_risk = MR_ANON_RISK_UNKNOWN;
    out->zram_receiving = 0;
    out->disk_swap_receiving = 0;
    out->scope_swap_observed = 0;
    out->zram_only_observed = 0;
    out->zram_failed_writes_delta = -1;
    out->zram_unhealthy_grew = 0;
    out->zram_healthy_room_bytes = -1;
    out->zram_healthy_devices = 0;
    out->zram_unhealthy_devices = 0;

    struct mr_anon_config local;
    if (!cfg) {
        mr_anon_config_default(&local);
        cfg = &local;
    }
    if (scope_fd < 0) {
        set_refused(out, MR_ANON_STOP_NO_SCOPE);
        return 0;
    }
    if (check_scope_identity(scope_fd) != 0) {
        set_refused(out, MR_ANON_STOP_NO_SCOPE);
        return 0;
    }
    if (cfg->swappiness < 1 || cfg->swappiness > 200) {
        set_refused(out, MR_ANON_STOP_BAD_SWAPPINESS);
        return 0;
    }
    if (cfg->budget_bytes == 0) {
        out->status = MR_ANON_BAD_REQUEST;
        return -1;
    }
    uint64_t batch = cfg->batch_bytes ? cfg->batch_bytes : 32ull * MIB;
    uint32_t max_batches = cfg->max_batches ? cfg->max_batches : 64;
    const char *meminfo_path = cfg->meminfo_path ? cfg->meminfo_path
                                                 : "/proc/meminfo";
    const char *psi_path = cfg->psi_path ? cfg->psi_path
                                         : "/proc/pressure/memory";
    const char *vmstat_path = cfg->vmstat_path ? cfg->vmstat_path
                                               : "/proc/vmstat";
    const char *swaps_path = cfg->swaps_path ? cfg->swaps_path
                                             : "/proc/swaps";

    struct scope_stats s0;
    if (read_scope_stats(scope_fd, &s0) != 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    out->scope_anon_before = s0.anon;
    out->scope_file_before = s0.file;
    out->scope_inactive_anon_before = s0.inactive_anon;
    int64_t scope_swap_before = -1;
    if (read_scope_swap_current(scope_fd, &scope_swap_before) != 0) {
        set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
        return 0;
    }
    out->scope_swap_current_before = scope_swap_before;
    if (s0.anon < (int64_t)cfg->min_scope_anon_bytes) {
        set_refused(out, MR_ANON_STOP_NO_ANON);
        return 0;
    }
    uint32_t fraction = cfg->anon_fraction_percent
                            ? cfg->anon_fraction_percent
                            : 50u;
    if (fraction > 100u) fraction = 100u;
    int64_t cap_basis = s0.anon;
    if (cfg->use_inactive_anon_cap && s0.inactive_anon >= 0)
        cap_basis = s0.inactive_anon;
    uint64_t anon_cap = cap_basis > 0
                            ? (uint64_t)cap_basis * fraction / 100u : 0;
    if (anon_cap == 0) {
        set_refused(out, MR_ANON_STOP_NO_ANON);
        return 0;
    }

    struct mr_zram_pool z0;
    if (anon_pool_read(cfg, &z0) != 0 || !z0.any_readable) {
        set_refused(out, MR_ANON_STOP_ZRAM_UNREADABLE);
        return 0;
    }
    out->zram_orig_before = z0.total_orig;
    out->zram_compr_before = z0.total_compr;
    out->zram_used_before = z0.total_used;
    out->zram_healthy_devices = z0.healthy_swap_count;
    out->zram_unhealthy_devices = z0.unhealthy_swap_count;
    if (!z0.swaps_readable) {
        set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
        return 0;
    }
    if (z0.healthy_swap_count == 0 || z0.unhealthy_swap_count > 0) {
        set_refused(out, MR_ANON_STOP_ZRAM_UNHEALTHY);
        return 0;
    }
    if (z0.healthy_swap_compr <= 0 || z0.healthy_swap_orig <= 0) {
        set_refused(out, MR_ANON_STOP_ZRAM_RATIO_LOW);
        return 0;
    }
    uint64_t ratio_centi = (uint64_t)z0.healthy_swap_ratio_centi;
    if (ratio_centi < cfg->min_compression_ratio_centi) {
        set_refused(out, MR_ANON_STOP_ZRAM_RATIO_LOW);
        return 0;
    }
    uint64_t room_anon = 0, room_logical = 0, room_physical = 0;
    int room_unlimited = 0;
    (void)mr_zram_pool_room(&z0, cfg->zram_room_reserve_bytes,
                            cfg->min_compression_ratio_centi,
                            &room_anon, &room_logical, &room_physical,
                            &room_unlimited);
    out->zram_healthy_room_bytes = (int64_t)room_anon;
    if (room_anon < batch) {
        set_refused(out, MR_ANON_STOP_ZRAM_FULL);
        return 0;
    }

    uint64_t request = cfg->budget_bytes;
    if (request > anon_cap) request = anon_cap;
    if (request > room_anon) request = room_anon;
    uint64_t max_by_batches = batch;
    if (max_batches > 1) {
        if (batch > UINT64_MAX / max_batches) max_by_batches = UINT64_MAX;
        else max_by_batches = batch * max_batches;
    }
    if (request > max_by_batches) request = max_by_batches;
    if (request == 0) {
        set_refused(out, MR_ANON_STOP_NO_ANON);
        return 0;
    }
    if (batch > request) batch = request;

    int64_t last_refault_anon = s0.refault_anon_pages;
    int refault_anon_chain_ok = s0.refault_anon_pages >= 0;
    int64_t psi_before = parse_psi_some_centi(psi_path);
    if (psi_before < 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    out->psi_before_centi = psi_before;
    out->psi_peak_centi = psi_before;
    if (cfg->psi_stop_centi > 0 &&
        psi_before >= (int64_t)cfg->psi_stop_centi) {
        set_refused(out, MR_ANON_STOP_PSI_HIGH);
        return 0;
    }
    if (cfg->refault_limit_bytes > 0 && s0.refault_anon_pages < 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    int64_t swap_in0 = -1, swap_out0 = -1;
    if (parse_vmstat_swap(vmstat_path, &swap_in0, &swap_out0) != 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    int64_t mem_before = parse_meminfo_bytes(meminfo_path, "MemAvailable");
    if (mem_before < 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    out->mem_available_before = mem_before;
    struct swaps_stats sw0;
    if (parse_swaps(swaps_path, &sw0) != 0) {
        set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
        return 0;
    }
    out->zram_swap_used_before = sw0.zram_used;
    out->disk_swap_used_before = sw0.disk_used;

    /* Preflight: measure the swap backend before any write. */
    struct mr_anon_preflight pf;
    memset(&pf, 0, sizeof pf);
    int zram_healthy = z0.healthy_swap_count > 0 &&
                       z0.unhealthy_swap_count == 0 &&
                       ratio_centi >= cfg->min_compression_ratio_centi &&
                       room_anon >= batch;
    if (g_preflight_hook) {
        g_preflight_hook(&pf);
        if (mr_anon_preflight_evaluate(&pf, cfg) != 0) {
            set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
            return 0;
        }
    } else {
        int64_t t0 = now_ms();
        uint32_t window = cfg->preflight_window_ms ? cfg->preflight_window_ms
                                                   : 200u;
        sleep_ms((int64_t)window);
        int64_t t1 = now_ms();
        struct mr_zram_pool z1;
        struct swaps_stats sw1;
        int64_t in1 = -1, out1 = -1, scope_swap1 = -1;
        int64_t psi1 = parse_psi_some_centi(psi_path);
        if (anon_pool_read(cfg, &z1) != 0 ||
            parse_swaps(swaps_path, &sw1) != 0 ||
            parse_vmstat_swap(vmstat_path, &in1, &out1) != 0 || psi1 < 0 ||
            read_scope_swap_current(scope_fd, &scope_swap1) != 0) {
            set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
            return 0;
        }
        fill_preflight_from_reads(&pf, &z0, &z1, &sw0, &sw1, swap_in0,
                                  swap_out0, in1, out1, scope_swap_before,
                                  scope_swap1, psi1, t1 - t0, zram_healthy);
        if (mr_anon_preflight_evaluate(&pf, cfg) != 0) {
            set_refused(out, MR_ANON_STOP_SWAP_MEASUREMENT);
            return 0;
        }
    }
    out->preflight_pswpout_pages_per_s = pf.pswpout_pages_per_s;
    out->preflight_disk_swap_delta_bytes = pf.disk_swap_used_delta_bytes;
    out->preflight_zram_delta_bytes = pf.zram_orig_delta_bytes;
    out->preflight_scope_swap_delta_bytes =
        pf.scope_swap_current_delta_bytes;
    out->preflight_window_ms = pf.window_ms;
    out->backend_observed = pf.backend_observed;
    out->backend_risk = pf.risk;
    out->zram_receiving = pf.zram_orig_delta_bytes > 0 ||
                          pf.zram_used_delta_bytes > 0 ||
                          pf.zram_swap_used_delta_bytes > 0;
    out->disk_swap_receiving = pf.disk_swap_used_delta_bytes > 0;
    if (pf.risk == MR_ANON_RISK_UNKNOWN) {
        set_refused(out, MR_ANON_STOP_BACKEND_UNKNOWN);
        return 0;
    }
    if (pf.risk == MR_ANON_RISK_HIGH) {
        if (strstr(pf.reason, "psi_high"))
            set_refused(out, MR_ANON_STOP_PSI_HIGH);
        else if (strstr(pf.reason, "zram_unhealthy"))
            set_refused(out, MR_ANON_STOP_ZRAM_UNHEALTHY);
        else
            set_refused(out, MR_ANON_STOP_DISK_SWAP_ACTIVE);
        return 0;
    }
    if (pf.risk == MR_ANON_RISK_MEDIUM) {
        uint32_t keep = cfg->medium_risk_budget_percent
                            ? cfg->medium_risk_budget_percent
                            : 50u;
        if (keep > 100u) keep = 100u;
        request = request * keep / 100u;
        if (request == 0) {
            set_refused(out, MR_ANON_STOP_NO_ANON);
            return 0;
        }
        if (batch > request) batch = request;
    }

    uint64_t requested = 0, accepted = 0;
    uint32_t attempted = 0, acc_batches = 0, rej_batches = 0;
    int64_t stop = MR_ANON_STOP_NONE;
    int32_t last_err = 0;
    int64_t psi_peak = psi_before;
    int64_t swap_in_total = 0, swap_out_total = 0;
    int64_t swap_out_peak_rate = 0;
    int swap_measured = 0;
    int saw_zram = out->zram_receiving;
    int saw_disk = out->disk_swap_receiving;
    int worst_risk = pf.risk;
    int64_t scope_swap_total = 0;
    int scope_swap_measured = 0;

    while (requested < request && attempted < max_batches) {
        if (check_scope_identity(scope_fd) != 0) {
            stop = MR_ANON_STOP_IDENTITY_CHANGED;
            break;
        }
        int64_t psi_now = parse_psi_some_centi(psi_path);
        if (psi_now < 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (psi_now > psi_peak) psi_peak = psi_now;
        if (cfg->psi_stop_centi > 0 &&
            psi_now >= (int64_t)cfg->psi_stop_centi) {
            stop = MR_ANON_STOP_PSI_HIGH;
            break;
        }
        if (cfg->psi_rise_stop_centi > 0 &&
            psi_now >= psi_before + (int64_t)cfg->psi_rise_stop_centi) {
            stop = MR_ANON_STOP_PSI_ROSE;
            break;
        }
        uint64_t bytes = batch;
        if (bytes > request - requested) bytes = request - requested;

        struct scope_stats sb, sa;
        struct mr_zram_pool zb, za;
        struct swaps_stats swb, swa;
        int64_t in_b = -1, out_b = -1, in_a = -1, out_a = -1;
        int64_t scope_swap_b = -1, scope_swap_a = -1;
        if (read_scope_stats(scope_fd, &sb) != 0 ||
            anon_pool_read(cfg, &zb) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (read_scope_swap_current(scope_fd, &scope_swap_b) != 0) {
            stop = MR_ANON_STOP_SWAP_MEASUREMENT;
            break;
        }
        if (parse_swaps(swaps_path, &swb) != 0) {
            stop = MR_ANON_STOP_SWAP_MEASUREMENT;
            break;
        }
        if (parse_vmstat_swap(vmstat_path, &in_b, &out_b) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (cfg->refault_limit_bytes > 0) {
            if (sb.refault_anon_pages < 0) {
                refault_anon_chain_ok = 0;
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
                break;
            }
            if (last_refault_anon >= 0 &&
                sb.refault_anon_pages < last_refault_anon) {
                refault_anon_chain_ok = 0;
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
                break;
            }
        }
        int64_t t0 = now_ms();
        int werr = 0;
        attempted++;
        /* requested_bytes counts what was asked of memory.reclaim, including a
         * write the kernel rejects; accepted_bytes only counts successful
         * writes.  The execution classifier needs both facts distinct. */
        requested += bytes;
        if (write_reclaim(scope_fd, bytes, cfg->swappiness, &werr) != 0) {
            rej_batches++;
            last_err = werr;
            if (werr == EAGAIN) stop = MR_ANON_STOP_EAGAIN;
            else if (werr == EIO) stop = MR_ANON_STOP_SHORT_WRITE;
            else if (werr == EACCES && check_scope_identity(scope_fd) != 0)
                stop = MR_ANON_STOP_IDENTITY_CHANGED;
            else stop = MR_ANON_STOP_WRITE_ERROR;
            break;
        }
        accepted += bytes;
        acc_batches++;
        if (cfg->batch_pause_ms > 0) sleep_ms((int64_t)cfg->batch_pause_ms);
        int64_t t1 = now_ms();

        if (read_scope_stats(scope_fd, &sa) != 0 ||
            anon_pool_read(cfg, &za) != 0) {
            refault_anon_chain_ok = 0;
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (sa.refault_anon_pages < 0 ||
            (last_refault_anon >= 0 &&
             sa.refault_anon_pages < last_refault_anon)) {
            refault_anon_chain_ok = 0;
        }
        if (sa.refault_anon_pages >= 0)
            last_refault_anon = sa.refault_anon_pages;
        if (read_scope_swap_current(scope_fd, &scope_swap_a) != 0) {
            stop = MR_ANON_STOP_SWAP_MEASUREMENT;
            break;
        }
        if (parse_swaps(swaps_path, &swa) != 0) {
            stop = MR_ANON_STOP_SWAP_MEASUREMENT;
            break;
        }
        int64_t psi_after = parse_psi_some_centi(psi_path);
        if (psi_after < 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (psi_after > psi_peak) psi_peak = psi_after;
        if (parse_vmstat_swap(vmstat_path, &in_a, &out_a) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        swap_measured = 1;
        if (in_a < in_b || out_a < out_b) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        struct mr_zram_delta zd;
        mr_zram_pool_delta(&zb, &za, &zd);
        if (zd.failed_increased || zd.unhealthy_grew || zd.devices_changed) {
            out->zram_failed_writes_delta = zd.failed_writes;
            out->zram_unhealthy_grew = zd.unhealthy_grew;
            stop = MR_ANON_STOP_ZRAM_UNHEALTHY;
            break;
        }
        int64_t zram_orig_d = zd.orig;
        int64_t zram_compr_d = zd.compr;
        int64_t zram_used_d = zd.used;
        int64_t zram_swap_d = swa.zram_used - swb.zram_used;
        int64_t disk_swap_d = swa.disk_used - swb.disk_used;
        swap_in_total += in_a - in_b;
        int64_t out_delta = out_a - out_b;
        swap_out_total += out_delta;
        scope_swap_total += scope_swap_a - scope_swap_b;
        scope_swap_measured = 1;
        int64_t dt = t1 - t0;
        if (dt < 1) dt = 1;
        int64_t expected_pages = (int64_t)(bytes / anon_page_size());
        int64_t extra = out_delta > expected_pages ? out_delta - expected_pages
                                                   : 0;
        int64_t rate = extra * 1000 / dt;
        if (rate > swap_out_peak_rate) swap_out_peak_rate = rate;
        int batch_zram = zram_orig_d > 0 || zram_used_d > 0 || zram_swap_d > 0;
        int batch_disk = disk_swap_d > 0;
        if (batch_zram) saw_zram = 1;
        if (batch_disk) saw_disk = 1;
        if (cfg->allow_idle_preflight && !batch_zram && !batch_disk) {
            stop = MR_ANON_STOP_NO_ANON;
            break;
        }
        int batch_backend = MR_ANON_BACKEND_NONE;
        if (batch_zram && batch_disk) batch_backend = MR_ANON_BACKEND_MIXED;
        else if (batch_zram) batch_backend = MR_ANON_BACKEND_ZRAM;
        else if (batch_disk) batch_backend = MR_ANON_BACKEND_DISK;
        int batch_risk = pf.risk;
        if (psi_after >= (int64_t)cfg->psi_stop_centi) {
            batch_risk = MR_ANON_RISK_HIGH;
        } else if (batch_backend == MR_ANON_BACKEND_DISK) {
            batch_risk = MR_ANON_RISK_HIGH;
        } else if (batch_backend == MR_ANON_BACKEND_MIXED) {
            batch_risk = MR_ANON_RISK_MEDIUM;
        } else if (batch_backend == MR_ANON_BACKEND_ZRAM) {
            batch_risk = MR_ANON_RISK_LOW;
        }
        if (batch_risk > worst_risk) worst_risk = batch_risk;
        if (cfg->swap_io_limit_pages_per_s > 0 &&
            rate > (int64_t)cfg->swap_io_limit_pages_per_s) {
            stop = MR_ANON_STOP_SWAP_IO;
            break;
        }
        if (cfg->psi_stop_centi > 0 &&
            psi_after >= (int64_t)cfg->psi_stop_centi) {
            stop = MR_ANON_STOP_PSI_HIGH;
            break;
        }
        if (cfg->psi_rise_stop_centi > 0 &&
            psi_after >= psi_before + (int64_t)cfg->psi_rise_stop_centi) {
            stop = MR_ANON_STOP_PSI_ROSE;
            break;
        }
        if (cfg->refault_limit_bytes > 0) {
            if (sa.refault_anon_pages < 0 || sb.refault_anon_pages < 0 ||
                sa.refault_anon_pages < sb.refault_anon_pages) {
                refault_anon_chain_ok = 0;
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
                break;
            }
            int64_t delta_pages = sa.refault_anon_pages - sb.refault_anon_pages;
            int64_t page_bytes = anon_page_size();
            if (delta_pages > 0 &&
                (uint64_t)delta_pages >
                    cfg->refault_limit_bytes / (uint64_t)page_bytes) {
                stop = MR_ANON_STOP_REFAULT;
                break;
            }
        }
        if (zram_compr_d > 0 && zram_orig_d > 0 &&
            (uint64_t)zram_orig_d * 100u <
                (uint64_t)zram_compr_d * cfg->min_compression_ratio_centi) {
            stop = MR_ANON_STOP_ZRAM_COST;
            break;
        }
        if (zram_used_d > (int64_t)bytes) {
            stop = MR_ANON_STOP_ZRAM_COST;
            break;
        }
        if (batch_risk == MR_ANON_RISK_HIGH) {
            stop = MR_ANON_STOP_DISK_SWAP_ACTIVE;
            break;
        }
        if (batch_risk == MR_ANON_RISK_UNKNOWN) {
            stop = MR_ANON_STOP_BACKEND_UNKNOWN;
            break;
        }
        if (requested >= request) {
            stop = MR_ANON_STOP_BUDGET_MET;
            break;
        }
    }
    if (stop == MR_ANON_STOP_NONE && requested < request &&
        attempted >= max_batches)
        stop = MR_ANON_STOP_BUDGET_MET;

    struct scope_stats sf;
    struct mr_zram_pool zf;
    struct swaps_stats swf;
    int have_final = read_scope_stats(scope_fd, &sf) == 0;
    int have_zfinal = anon_pool_read(cfg, &zf) == 0;
    int have_swfinal = parse_swaps(swaps_path, &swf) == 0;
    int64_t scope_swap_after = -1;
    int have_scope_swap_final =
        read_scope_swap_current(scope_fd, &scope_swap_after) == 0;
    int64_t mem_after = parse_meminfo_bytes(meminfo_path, "MemAvailable");
    if (have_final) {
        out->scope_anon_after = sf.anon;
        out->scope_file_after = sf.file;
        out->scope_inactive_anon_after = sf.inactive_anon;
        if (refault_anon_chain_ok && s0.refault_anon_pages >= 0 &&
            sf.refault_anon_pages >= 0 &&
            sf.refault_anon_pages < last_refault_anon) {
            refault_anon_chain_ok = 0;
            if (stop == MR_ANON_STOP_NONE ||
                stop == MR_ANON_STOP_BUDGET_MET)
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
        }
        if (refault_anon_chain_ok && s0.refault_anon_pages >= 0 &&
            sf.refault_anon_pages >= 0 &&
            sf.refault_anon_pages >= last_refault_anon &&
            sf.refault_anon_pages >= s0.refault_anon_pages) {
            uint64_t diff = (uint64_t)(sf.refault_anon_pages -
                                       s0.refault_anon_pages);
            uint64_t page_bytes = (uint64_t)anon_page_size();
            if (diff <= (uint64_t)INT64_MAX / page_bytes)
                out->refault_anon_delta_bytes = (int64_t)(diff * page_bytes);
        }
    }
    if (have_zfinal) {
        out->zram_orig_after = zf.total_orig;
        out->zram_compr_after = zf.total_compr;
        out->zram_used_after = zf.total_used;
    }
    if (have_swfinal) {
        out->zram_swap_used_after = swf.zram_used;
        out->disk_swap_used_after = swf.disk_used;
    }
    if (have_scope_swap_final) {
        out->scope_swap_current_after = scope_swap_after;
        if (out->scope_swap_current_before >= 0)
            out->scope_swap_current_delta_bytes =
                out->scope_swap_current_after -
                out->scope_swap_current_before;
    }
    if (mem_after >= 0) out->mem_available_after = mem_after;
    int64_t psi_final = parse_psi_some_centi(psi_path);
    if (psi_final >= 0) {
        if (psi_final > psi_peak) psi_peak = psi_final;
        out->psi_after_centi = psi_final;
    }
    out->psi_peak_centi = psi_peak;
    out->requested_bytes = requested;
    out->accepted_bytes = accepted;
    out->batches_attempted = attempted;
    out->batches_accepted = acc_batches;
    out->batches_rejected = rej_batches;
    out->error_code = last_err;
    out->stop = stop;
    if (swap_measured) {
        out->swap_in_pages = swap_in_total;
        out->swap_out_pages = swap_out_total;
        out->swap_out_pages_per_s = swap_out_peak_rate;
    }
    if (out->scope_anon_before >= 0 && out->scope_anon_after >= 0) {
        out->scope_anon_drop_bytes =
            out->scope_anon_before - out->scope_anon_after;
    }
    if (out->scope_file_before >= 0 && out->scope_file_after >= 0) {
        out->scope_file_drop_bytes =
            out->scope_file_before - out->scope_file_after;
    }
    if (out->zram_orig_before >= 0 && out->zram_orig_after >= 0)
        out->zram_orig_delta_bytes =
            out->zram_orig_after - out->zram_orig_before;
    if (out->zram_compr_before >= 0 && out->zram_compr_after >= 0)
        out->zram_compr_delta_bytes =
            out->zram_compr_after - out->zram_compr_before;
    if (out->zram_used_before >= 0 && out->zram_used_after >= 0)
        out->zram_used_delta_bytes =
            out->zram_used_after - out->zram_used_before;
    if (out->zram_swap_used_before >= 0 && out->zram_swap_used_after >= 0)
        out->zram_swap_used_delta_bytes =
            out->zram_swap_used_after - out->zram_swap_used_before;
    if (out->disk_swap_used_before >= 0 && out->disk_swap_used_after >= 0)
        out->disk_swap_used_delta_bytes =
            out->disk_swap_used_after - out->disk_swap_used_before;
    if (out->mem_available_before >= 0 && out->mem_available_after >= 0)
        out->mem_available_delta_bytes =
            out->mem_available_after - out->mem_available_before;
    if (out->scope_anon_drop_bytes >= 0 && out->zram_used_delta_bytes >= 0) {
        out->scope_local_net_observation_bytes =
            out->scope_anon_drop_bytes - out->zram_used_delta_bytes;
    }
    if (saw_zram && saw_disk)
        out->backend_observed = MR_ANON_BACKEND_MIXED;
    else if (saw_zram)
        out->backend_observed = MR_ANON_BACKEND_ZRAM;
    else if (saw_disk)
        out->backend_observed = MR_ANON_BACKEND_DISK;
    out->zram_receiving = saw_zram;
    out->disk_swap_receiving = saw_disk;
    out->backend_risk = worst_risk;
    out->scope_swap_observed =
        (out->scope_swap_current_delta_bytes > 0) ||
        (scope_swap_measured && scope_swap_total > 0);
    /* Observation semantics only: ZRAM received new swap, disk swap did not
     * grow, zram is healthy, risk stayed LOW, and the target scope's own
     * memory.swap.current grew.  This is still not a causal guarantee. */
    out->zram_only_observed =
        out->backend_observed == MR_ANON_BACKEND_ZRAM &&
        saw_zram && !saw_disk && worst_risk == MR_ANON_RISK_LOW &&
        zram_healthy && out->scope_swap_observed;
    if (accepted == 0) {
        out->status = (stop == MR_ANON_STOP_NONE) ? MR_ANON_STOPPED
                                                  : MR_ANON_REFUSED;
    } else if (stop == MR_ANON_STOP_NONE || stop == MR_ANON_STOP_BUDGET_MET) {
        out->status = MR_ANON_OK;
    } else {
        out->status = MR_ANON_PARTIAL;
    }
    return 0;
}

const char *mr_anon_stop_name(int64_t stop)
{
    switch (stop) {
    case MR_ANON_STOP_NONE: return "none";
    case MR_ANON_STOP_BAD_SWAPPINESS: return "bad_swappiness";
    case MR_ANON_STOP_NO_SCOPE: return "no_scope";
    case MR_ANON_STOP_NO_ANON: return "no_anon";
    case MR_ANON_STOP_ZRAM_UNREADABLE: return "zram_unreadable";
    case MR_ANON_STOP_ZRAM_NO_LIMIT: return "zram_no_limit";
    case MR_ANON_STOP_ZRAM_FULL: return "zram_full";
    case MR_ANON_STOP_ZRAM_RATIO_LOW: return "zram_ratio_low";
    case MR_ANON_STOP_PSI_HIGH: return "psi_high";
    case MR_ANON_STOP_MEASUREMENT_UNAVAILABLE: return "measurement_unavailable";
    case MR_ANON_STOP_EAGAIN: return "eagain";
    case MR_ANON_STOP_SHORT_WRITE: return "short_write";
    case MR_ANON_STOP_WRITE_ERROR: return "write_error";
    case MR_ANON_STOP_PSI_ROSE: return "psi_rose";
    case MR_ANON_STOP_REFAULT: return "refault";
    case MR_ANON_STOP_ZRAM_COST: return "zram_cost";
    case MR_ANON_STOP_SWAP_IO: return "swap_io";
    case MR_ANON_STOP_BUDGET_MET: return "budget_met";
    case MR_ANON_STOP_DISK_SWAP_ACTIVE: return "disk_swap_active";
    case MR_ANON_STOP_BACKEND_UNKNOWN: return "backend_unknown";
    case MR_ANON_STOP_IDENTITY_CHANGED: return "identity_changed";
    case MR_ANON_STOP_SWAP_MEASUREMENT: return "swap_measurement";
    case MR_ANON_STOP_ZRAM_UNHEALTHY: return "zram_unhealthy";
    default: return "unknown";
    }
}

const char *mr_anon_status_name(int64_t status)
{
    switch (status) {
    case MR_ANON_OK: return "ok";
    case MR_ANON_PARTIAL: return "partial";
    case MR_ANON_STOPPED: return "stopped";
    case MR_ANON_REFUSED: return "refused";
    case MR_ANON_BAD_REQUEST: return "bad_request";
    default: return "unknown";
    }
}

const char *mr_anon_backend_name(int backend)
{
    switch (backend) {
    case MR_ANON_BACKEND_ZRAM: return "zram";
    case MR_ANON_BACKEND_DISK: return "disk";
    case MR_ANON_BACKEND_MIXED: return "mixed";
    case MR_ANON_BACKEND_NONE: return "none";
    default: return "unknown";
    }
}

const char *mr_anon_risk_name(int risk)
{
    switch (risk) {
    case MR_ANON_RISK_LOW: return "low";
    case MR_ANON_RISK_MEDIUM: return "medium";
    case MR_ANON_RISK_HIGH: return "high";
    default: return "unknown";
    }
}
