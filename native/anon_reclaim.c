/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12: per-scope anonymous reclaim to ZRAM/swap via cgroup v2 memory.reclaim
 * with swappiness > 0. See native/anon_reclaim.h for the contract.
 *
 * Measured on the target host (kernel 7.2.15-1-omarchy, cgroup v2) with a
 * throwaway child cgroup holding ~600 MiB anon and ~0 MiB file cache:
 *
 *   write "128M swappiness=0"   -> EAGAIN, 0 bytes reclaimed, anon unchanged
 *   write "128M"                -> accepted, 128 MiB reclaimed, ALL from anon
 *   write "128M swappiness=200" -> accepted, 128 MiB reclaimed, ALL from anon
 *
 * The file-first engine (balance_reclaim.c) deliberately only writes
 * swappiness=0. This file is the explicit, guarded anon path: it never writes
 * a bare byte count and never writes swappiness=0.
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

#define MIB (1024ull * 1024ull)
#define PAGE_BYTES 4096ull

static mr_anon_write_hook g_hook;
static int g_hook_errno;

void mr_anon_set_write_hook(mr_anon_write_hook hook) { g_hook = hook; }
void mr_anon_test_set_write_errno(int err) { g_hook_errno = err; }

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
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ssize_t got = read(fd, buf, cap - 1);
    int saved = errno;
    close(fd);
    if (got <= 0) {
        errno = saved;
        return -1;
    }
    buf[got] = '\0';
    return got;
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
};

static int parse_zram(const char *path, struct zram_stats *out)
{
    out->orig = out->compr = out->used = out->limit = out->max_used = -1;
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
    cfg->zram_mm_stat_path = "/sys/block/zram0/mm_stat";
    cfg->zram_disksize_path = "/sys/block/zram0/disksize";
    cfg->meminfo_path = "/proc/meminfo";
    cfg->psi_path = "/proc/pressure/memory";
    cfg->vmstat_path = "/proc/vmstat";
}

static void set_refused(struct mr_anon_result *out, int64_t stop)
{
    out->status = MR_ANON_REFUSED;
    out->stop = stop;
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
    out->zram_orig_before = out->zram_orig_after = -1;
    out->zram_compr_before = out->zram_compr_after = -1;
    out->zram_used_before = out->zram_used_after = -1;
    out->mem_available_before = out->mem_available_after = -1;
    out->psi_before_centi = out->psi_after_centi = out->psi_peak_centi = -1;
    out->refault_anon_delta_bytes = -1;
    out->swap_in_pages = out->swap_out_pages = -1;
    out->swap_out_pages_per_s = -1;
    out->net_physical_estimate_bytes = -1;

    struct mr_anon_config local;
    if (!cfg) {
        mr_anon_config_default(&local);
        cfg = &local;
    }
    if (scope_fd < 0) {
        set_refused(out, MR_ANON_STOP_NO_SCOPE);
        return 0;
    }
    struct stat st;
    if (fstat(scope_fd, &st) != 0 || !S_ISDIR(st.st_mode) ||
        st.st_uid != geteuid()) {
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
    const char *zram_path = cfg->zram_mm_stat_path
                                ? cfg->zram_mm_stat_path
                                : "/sys/block/zram0/mm_stat";
    const char *disksize_path = cfg->zram_disksize_path
                                    ? cfg->zram_disksize_path
                                    : "/sys/block/zram0/disksize";
    const char *meminfo_path = cfg->meminfo_path ? cfg->meminfo_path
                                                 : "/proc/meminfo";
    const char *psi_path = cfg->psi_path ? cfg->psi_path
                                         : "/proc/pressure/memory";
    const char *vmstat_path = cfg->vmstat_path ? cfg->vmstat_path
                                               : "/proc/vmstat";

    struct scope_stats s0;
    if (read_scope_stats(scope_fd, &s0) != 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    out->scope_anon_before = s0.anon;
    out->scope_file_before = s0.file;
    out->scope_inactive_anon_before = s0.inactive_anon;
    if (s0.anon < (int64_t)cfg->min_scope_anon_bytes) {
        set_refused(out, MR_ANON_STOP_NO_ANON);
        return 0;
    }
    uint32_t fraction = cfg->anon_fraction_percent
                            ? cfg->anon_fraction_percent
                            : 50u;
    if (fraction > 100u) fraction = 100u;
    uint64_t anon_cap = (uint64_t)s0.anon * fraction / 100u;
    if (anon_cap == 0) {
        set_refused(out, MR_ANON_STOP_NO_ANON);
        return 0;
    }

    struct zram_stats z0;
    if (parse_zram(zram_path, &z0) != 0) {
        set_refused(out, MR_ANON_STOP_ZRAM_UNREADABLE);
        return 0;
    }
    out->zram_orig_before = z0.orig;
    out->zram_compr_before = z0.compr;
    out->zram_used_before = z0.used;
    if (z0.compr <= 0 || z0.orig <= 0) {
        set_refused(out, MR_ANON_STOP_ZRAM_RATIO_LOW);
        return 0;
    }
    uint64_t ratio_centi = (uint64_t)z0.orig * 100u / (uint64_t)z0.compr;
    if (ratio_centi < cfg->min_compression_ratio_centi) {
        set_refused(out, MR_ANON_STOP_ZRAM_RATIO_LOW);
        return 0;
    }
    int64_t disksize = parse_u64_file(disksize_path);
    uint64_t cap = 0;
    if (z0.limit > 0) cap = (uint64_t)z0.limit;
    else if (z0.max_used > 0) cap = (uint64_t)z0.max_used;
    else if (disksize > 0) cap = (uint64_t)disksize;
    else {
        set_refused(out, MR_ANON_STOP_ZRAM_NO_LIMIT);
        return 0;
    }
    if ((uint64_t)z0.used >= cap) {
        set_refused(out, MR_ANON_STOP_ZRAM_FULL);
        return 0;
    }
    uint64_t room_compressed = cap - (uint64_t)z0.used;
    if (room_compressed <= cfg->zram_room_reserve_bytes) {
        set_refused(out, MR_ANON_STOP_ZRAM_FULL);
        return 0;
    }
    room_compressed -= cfg->zram_room_reserve_bytes;
    double room_anon_d = (double)room_compressed *
                         ((double)z0.orig / (double)z0.compr);
    uint64_t room_anon = room_anon_d >= (double)UINT64_MAX
                             ? UINT64_MAX
                             : (uint64_t)room_anon_d;
    if (disksize > z0.orig) {
        uint64_t logical_room = (uint64_t)disksize - (uint64_t)z0.orig;
        if (room_anon > logical_room) room_anon = logical_room;
    }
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
    if (cfg->swap_io_limit_pages_per_s > 0 &&
        parse_vmstat_swap(vmstat_path, &swap_in0, &swap_out0) != 0) {
        set_refused(out, MR_ANON_STOP_MEASUREMENT_UNAVAILABLE);
        return 0;
    }
    out->mem_available_before = parse_meminfo_bytes(meminfo_path,
                                                    "MemAvailable");

    uint64_t requested = 0, accepted = 0;
    uint32_t attempted = 0, acc_batches = 0, rej_batches = 0;
    int64_t stop = MR_ANON_STOP_NONE;
    int32_t last_err = 0;
    int64_t psi_peak = psi_before;
    int64_t swap_in_total = 0, swap_out_total = 0;
    int64_t swap_out_peak_rate = 0;
    int swap_measured = 0;

    while (requested < request && attempted < max_batches) {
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
        struct zram_stats zb, za;
        int64_t in_b = -1, out_b = -1, in_a = -1, out_a = -1;
        if (read_scope_stats(scope_fd, &sb) != 0 ||
            parse_zram(zram_path, &zb) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (cfg->swap_io_limit_pages_per_s > 0 &&
            parse_vmstat_swap(vmstat_path, &in_b, &out_b) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        int64_t t0 = now_ms();
        int werr = 0;
        attempted++;
        if (write_reclaim(scope_fd, bytes, cfg->swappiness, &werr) != 0) {
            rej_batches++;
            last_err = werr;
            if (werr == EAGAIN) stop = MR_ANON_STOP_EAGAIN;
            else if (werr == EIO) stop = MR_ANON_STOP_SHORT_WRITE;
            else stop = MR_ANON_STOP_WRITE_ERROR;
            break;
        }
        requested += bytes;
        accepted += bytes;
        acc_batches++;
        if (cfg->batch_pause_ms > 0) sleep_ms((int64_t)cfg->batch_pause_ms);
        int64_t t1 = now_ms();

        if (read_scope_stats(scope_fd, &sa) != 0 ||
            parse_zram(zram_path, &za) != 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        int64_t psi_after = parse_psi_some_centi(psi_path);
        if (psi_after < 0) {
            stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
            break;
        }
        if (psi_after > psi_peak) psi_peak = psi_after;

        if (cfg->swap_io_limit_pages_per_s > 0) {
            if (parse_vmstat_swap(vmstat_path, &in_a, &out_a) != 0) {
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
                break;
            }
            swap_measured = 1;
            if (in_a >= in_b) swap_in_total += in_a - in_b;
            if (out_a >= out_b) {
                int64_t out_delta = out_a - out_b;
                swap_out_total += out_delta;
                int64_t dt = t1 - t0;
                if (dt < 1) dt = 1;
                int64_t expected_pages = (int64_t)(bytes / PAGE_BYTES);
                int64_t extra = out_delta > expected_pages
                                    ? out_delta - expected_pages
                                    : 0;
                int64_t rate = extra * 1000 / dt;
                if (rate > swap_out_peak_rate) swap_out_peak_rate = rate;
                if (rate > (int64_t)cfg->swap_io_limit_pages_per_s) {
                    stop = MR_ANON_STOP_SWAP_IO;
                    break;
                }
            }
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
            if (sa.refault_anon_pages < 0 || sb.refault_anon_pages < 0) {
                stop = MR_ANON_STOP_MEASUREMENT_UNAVAILABLE;
                break;
            }
            int64_t delta_pages = sa.refault_anon_pages - sb.refault_anon_pages;
            if (delta_pages > 0 &&
                (uint64_t)delta_pages * PAGE_BYTES > cfg->refault_limit_bytes) {
                stop = MR_ANON_STOP_REFAULT;
                break;
            }
        }
        if (za.orig >= 0 && zb.orig >= 0 && za.compr >= 0 && zb.compr >= 0 &&
            za.used >= 0 && zb.used >= 0) {
            int64_t orig_d = za.orig - zb.orig;
            int64_t compr_d = za.compr - zb.compr;
            int64_t used_d = za.used - zb.used;
            if (compr_d > 0 && orig_d > 0 &&
                (uint64_t)orig_d * 100u <
                    (uint64_t)compr_d * cfg->min_compression_ratio_centi) {
                stop = MR_ANON_STOP_ZRAM_COST;
                break;
            }
            if (used_d > (int64_t)bytes) {
                stop = MR_ANON_STOP_ZRAM_COST;
                break;
            }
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
    struct zram_stats zf;
    int have_final = read_scope_stats(scope_fd, &sf) == 0;
    int have_zfinal = parse_zram(zram_path, &zf) == 0;
    if (have_final) {
        out->scope_anon_after = sf.anon;
        out->scope_file_after = sf.file;
        out->scope_inactive_anon_after = sf.inactive_anon;
        if (s0.refault_anon_pages >= 0 && sf.refault_anon_pages >= 0)
            out->refault_anon_delta_bytes =
                (sf.refault_anon_pages - s0.refault_anon_pages) *
                (int64_t)PAGE_BYTES;
    }
    if (have_zfinal) {
        out->zram_orig_after = zf.orig;
        out->zram_compr_after = zf.compr;
        out->zram_used_after = zf.used;
    }
    out->mem_available_after = parse_meminfo_bytes(meminfo_path,
                                                   "MemAvailable");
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
    if (out->scope_anon_before >= 0 && out->scope_anon_after >= 0 &&
        out->zram_used_before >= 0 && out->zram_used_after >= 0) {
        out->net_physical_estimate_bytes =
            (out->scope_anon_before - out->scope_anon_after) -
            (out->zram_used_after - out->zram_used_before);
    }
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
