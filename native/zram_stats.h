/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Multi-device ZRAM inventory and accounting (R17).
 *
 * Header-only on purpose: several standalone C units and their single-file
 * test harnesses include this without adding a link dependency.  Every
 * reader is read-only; nothing here writes sysfs or changes a device.
 */
#ifndef MEMREDUCT_ZRAM_STATS_H
#define MEMREDUCT_ZRAM_STATS_H

#include <dirent.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define MR_ZRAM_MAX_DEVICES 16
#define MR_ZRAM_NAME_MAX 32

struct mr_zram_dev {
    char name[MR_ZRAM_NAME_MAX];
    int present;
    int readable;
    int healthy;
    int degraded;
    int in_swaps;
    int priority;
    int64_t disksize;
    int64_t orig;
    int64_t compr;
    int64_t used;
    int64_t limit;
    int64_t max_used;
    int64_t failed_reads;
    int64_t failed_writes;
    int64_t invalid_io;
    int64_t notify_free;
    int64_t swap_size_kb;
    int64_t swap_used_kb;
    int64_t ratio_centi;
    char algorithm[32];
};

struct mr_zram_pool {
    int count;
    int present;
    int any_readable;
    int healthy_count;
    int unhealthy_count;
    int healthy_swap_count;
    int unhealthy_swap_count;
    int healthy_unlimited;
    int swaps_readable;
    struct mr_zram_dev dev[MR_ZRAM_MAX_DEVICES];
    int64_t total_disksize;
    int64_t total_orig;
    int64_t total_compr;
    int64_t total_used;
    int64_t total_max_used;
    int64_t total_failed_reads;
    int64_t total_failed_writes;
    int64_t healthy_disksize;
    int64_t healthy_orig;
    int64_t healthy_compr;
    int64_t healthy_used;
    int64_t healthy_max_used;
    int64_t healthy_ratio_centi;
    int64_t healthy_swap_orig;
    int64_t healthy_swap_compr;
    int64_t healthy_swap_used;
    int64_t healthy_swap_ratio_centi;
    int64_t healthy_room_logical;
    int64_t healthy_room_physical;
    int64_t healthy_room_anon;
    int64_t swap_zram_used_kb;
    int64_t swap_zram_size_kb;
    int64_t swap_disk_used_kb;
    int64_t swap_disk_size_kb;
};

struct mr_zram_delta {
    int64_t orig;
    int64_t compr;
    int64_t used;
    int64_t max_used;
    int64_t failed_reads;
    int64_t failed_writes;
    int unhealthy_grew;
    int failed_increased;
    int healthy_grew;
    int devices_changed;
};

static inline void mr_zram_copy_str(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) return;
    if (src == NULL) { dst[0] = '\0'; return; }
    size_t n = strlen(src);
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

static inline int mr_zram_build_path(char *dst, size_t cap, const char *a,
                                     const char *b, const char *c)
{
    size_t la = strlen(a), lb = strlen(b), lc = strlen(c);
    if (la + 1 + lb + 1 + lc + 1 > cap) return -1;
    memcpy(dst, a, la);
    dst[la] = '/';
    memcpy(dst + la + 1, b, lb);
    dst[la + 1 + lb] = '/';
    memcpy(dst + la + 1 + lb + 1, c, lc);
    dst[la + 1 + lb + 1 + lc] = '\0';
    return 0;
}

static inline int mr_zram_read_text(const char *path, char *buf, size_t cap)
{
    if (path == NULL || buf == NULL || cap == 0) return -1;
    FILE *f = fopen(path, "re");
    if (f == NULL) return -1;
    size_t got = fread(buf, 1, cap - 1, f);
    int failed = ferror(f);
    int saved = errno;
    (void)fclose(f);
    if (failed) { errno = saved; return -1; }
    buf[got] = '\0';
    return 0;
}

static inline int mr_zram_parse_u64(const char *text, int64_t *out)
{
    if (text == NULL || out == NULL) return -1;
    const char *p = text;
    while (*p == ' ' || *p == '\t' || *p == '\n') p++;
    uint64_t v = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        if (v > (UINT64_MAX - 9u) / 10u) return -1;
        v = v * 10u + (uint64_t)(*p - '0');
        p++;
        digits++;
    }
    if (digits == 0 || v > (uint64_t)INT64_MAX) return -1;
    *out = (int64_t)v;
    return 0;
}

static inline int mr_zram_name_is_device(const char *name);

static inline int mr_zram_pool_parse_swaps(const char *path, struct mr_zram_pool *pool)
{
    if (pool == NULL) return -1;
    pool->swaps_readable = 0;
    pool->swap_zram_used_kb = 0;
    pool->swap_zram_size_kb = 0;
    pool->swap_disk_used_kb = 0;
    pool->swap_disk_size_kb = 0;
    char text[16384];
    if (path == NULL || mr_zram_read_text(path, text, sizeof text) != 0)
        return -1;
    pool->swaps_readable = 1;
    char *line = strchr(text, '\n');
    if (line == NULL) return 0;
    line++;
    while (line != NULL && *line != '\0') {
        char name[128], type[16];
        unsigned long long size_kb = 0, used_kb = 0;
        int prio = 0;
        if (sscanf(line, "%127s %15s %llu %llu %d", name, type, &size_kb,
                   &used_kb, &prio) == 5) {
            const char *base = strrchr(name, '/');
            base = base ? base + 1 : name;
            int is_zram = mr_zram_name_is_device(base);
            if (is_zram) {
                pool->swap_zram_size_kb += (int64_t)size_kb;
                pool->swap_zram_used_kb += (int64_t)used_kb;
                for (int i = 0; i < pool->count; i++) {
                    if (strcmp(pool->dev[i].name, base) == 0) {
                        pool->dev[i].in_swaps = 1;
                        pool->dev[i].priority = prio;
                        pool->dev[i].swap_size_kb = (int64_t)size_kb;
                        pool->dev[i].swap_used_kb = (int64_t)used_kb;
                        break;
                    }
                }
            } else {
                pool->swap_disk_size_kb += (int64_t)size_kb;
                pool->swap_disk_used_kb += (int64_t)used_kb;
            }
        }
        char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return 0;
}

static inline int mr_zram_name_is_device(const char *name)
{
    if (name == NULL || strncmp(name, "zram", 4) != 0) return 0;
    const char *p = name + 4;
    if (*p == '\0') return 0;
    while (*p != '\0') {
        if (*p < '0' || *p > '9') return 0;
        p++;
    }
    return 1;
}

static inline void mr_zram_pool_read_device(const char *block_dir, const char *name,
                                       struct mr_zram_dev *d)
{
    memset(d, 0, sizeof *d);
    mr_zram_copy_str(d->name, sizeof d->name, name);
    d->present = 1;
    d->disksize = d->orig = d->compr = d->used = d->limit = d->max_used = -1;
    d->failed_reads = d->failed_writes = d->invalid_io = d->notify_free = -1;
    d->swap_size_kb = d->swap_used_kb = -1;
    char path[512], text[1024];
    int64_t v = 0;
    if (mr_zram_build_path(path, sizeof path, block_dir, name, "disksize") != 0) return;
    if (mr_zram_read_text(path, text, sizeof text) != 0 ||
        mr_zram_parse_u64(text, &v) != 0)
        return;
    d->disksize = v;
    if (mr_zram_build_path(path, sizeof path, block_dir, name, "mm_stat") != 0) return;
    if (mr_zram_read_text(path, text, sizeof text) != 0) return;
    unsigned long long orig = 0, compr = 0, used = 0, limit = 0, max_used = 0;
    if (sscanf(text, "%llu %llu %llu %llu %llu", &orig, &compr, &used,
               &limit, &max_used) < 5)
        return;
    d->orig = (int64_t)orig;
    d->compr = (int64_t)compr;
    d->used = (int64_t)used;
    d->limit = (int64_t)limit;
    d->max_used = (int64_t)max_used;
    if (mr_zram_build_path(path, sizeof path, block_dir, name, "io_stat") != 0) return;
    if (mr_zram_read_text(path, text, sizeof text) != 0) return;
    unsigned long long fr = 0, fw = 0, inv = 0, nf = 0;
    if (sscanf(text, "%llu %llu %llu %llu", &fr, &fw, &inv, &nf) < 4)
        return;
    d->failed_reads = (int64_t)fr;
    d->failed_writes = (int64_t)fw;
    d->invalid_io = (int64_t)inv;
    d->notify_free = (int64_t)nf;
    if (mr_zram_build_path(path, sizeof path, block_dir, name, "comp_algorithm") != 0) return;
    if (mr_zram_read_text(path, text, sizeof text) == 0) {
        char *lb = strchr(text, '[');
        char *rb = lb ? strchr(lb, ']') : NULL;
        if (lb && rb && rb > lb + 1) {
            size_t n = (size_t)(rb - lb - 1);
            if (n >= sizeof d->algorithm) n = sizeof d->algorithm - 1;
            memcpy(d->algorithm, lb + 1, n);
            d->algorithm[n] = '\0';
        } else {
            char *nl = strchr(text, '\n');
            if (nl) *nl = '\0';
            mr_zram_copy_str(d->algorithm, sizeof d->algorithm, text);
        }
    }
    if (mr_zram_build_path(path, sizeof path, block_dir, name, "mem_limit") != 0) return;
    if (mr_zram_read_text(path, text, sizeof text) == 0 &&
        mr_zram_parse_u64(text, &v) == 0 && d->limit == 0 && v > 0)
        d->limit = v;
    d->readable = 1;
    /* Health is operational state: readable with a positive disksize and no
     * read failures.  Historical failed_writes are reported separately as
     * degraded; new failed_writes are detected by mr_zram_pool_delta(). */
    d->healthy = (d->disksize > 0 && d->failed_reads == 0) ? 1 : 0;
    d->degraded = (d->failed_reads > 0 || d->failed_writes > 0) ? 1 : 0;
    if (d->orig > 0 && d->compr > 0)
        d->ratio_centi = d->orig * 100 / d->compr;
}

static inline void mr_zram_pool_summarize(struct mr_zram_pool *pool)
{
    pool->present = pool->count > 0 ? 1 : 0;
    pool->any_readable = 0;
    pool->healthy_count = 0;
    pool->unhealthy_count = 0;
    pool->healthy_swap_count = 0;
    pool->unhealthy_swap_count = 0;
    pool->healthy_unlimited = 0;
    pool->total_disksize = pool->total_orig = pool->total_compr = 0;
    pool->total_used = pool->total_max_used = 0;
    pool->total_failed_reads = pool->total_failed_writes = 0;
    pool->healthy_disksize = pool->healthy_orig = pool->healthy_compr = 0;
    pool->healthy_used = pool->healthy_max_used = 0;
    pool->healthy_ratio_centi = 0;
    pool->healthy_swap_orig = 0;
    pool->healthy_swap_compr = 0;
    pool->healthy_swap_used = 0;
    pool->healthy_swap_ratio_centi = 0;
    pool->healthy_room_logical = 0;
    pool->healthy_room_physical = 0;
    pool->healthy_room_anon = 0;
    for (int i = 0; i < pool->count; i++) {
        struct mr_zram_dev *d = &pool->dev[i];
        if (!d->readable) {
            pool->unhealthy_count++;
            if (d->in_swaps) pool->unhealthy_swap_count++;
            continue;
        }
        pool->any_readable = 1;
        pool->total_disksize += d->disksize;
        pool->total_orig += d->orig;
        pool->total_compr += d->compr;
        pool->total_used += d->used;
        pool->total_max_used += d->max_used;
        pool->total_failed_reads += d->failed_reads;
        pool->total_failed_writes += d->failed_writes;
        if (!d->healthy) {
            pool->unhealthy_count++;
            if (d->in_swaps) pool->unhealthy_swap_count++;
            continue;
        }
        pool->healthy_count++;
        pool->healthy_disksize += d->disksize;
        pool->healthy_orig += d->orig;
        pool->healthy_compr += d->compr;
        pool->healthy_used += d->used;
        pool->healthy_max_used += d->max_used;
        if (d->in_swaps) {
            pool->healthy_swap_count++;
            pool->healthy_swap_orig += d->orig;
            pool->healthy_swap_compr += d->compr;
            pool->healthy_swap_used += d->used;
        }
        /* Physical room is reported for every healthy device with an
         * explicit mem_limit.  Anonymous budget room is swap-only: a ZRAM
         * device that is not enabled as swap cannot receive anonymous pages. */
        int64_t logical = d->disksize > d->orig ? d->disksize - d->orig : 0;
        int64_t anon = 0;
        if (d->limit > 0) {
            int64_t physical = d->limit > d->used ? d->limit - d->used : 0;
            pool->healthy_room_physical += physical;
            if (d->in_swaps) {
                double ratio = (d->orig > 0 && d->compr > 0)
                                   ? (double)d->orig / (double)d->compr
                                   : 1.0;
                double anon_d = (double)physical * ratio;
                anon = anon_d >= (double)INT64_MAX ? INT64_MAX : (int64_t)anon_d;
                if (anon > logical) anon = logical;
            }
        } else if (d->in_swaps) {
            pool->healthy_unlimited = 1;
            anon = logical;
        }
        if (d->in_swaps) {
            /* Never sum logical room across devices as a guaranteed anon
             * budget.  Report the largest single-device room. */
            if (logical > pool->healthy_room_logical)
                pool->healthy_room_logical = logical;
            if (anon > pool->healthy_room_anon) pool->healthy_room_anon = anon;
        }
    }
    if (pool->healthy_orig > 0 && pool->healthy_compr > 0)
        pool->healthy_ratio_centi = pool->healthy_orig * 100 / pool->healthy_compr;
    if (pool->healthy_swap_orig > 0 && pool->healthy_swap_compr > 0)
        pool->healthy_swap_ratio_centi =
            pool->healthy_swap_orig * 100 / pool->healthy_swap_compr;
}

static inline int mr_zram_pool_read(const char *sys_root,
                                    const char *swaps_path,
                                    struct mr_zram_pool *out)
{
    if (out == NULL) return -1;
    memset(out, 0, sizeof *out);
    const char *sys = (sys_root != NULL && sys_root[0] != '\0') ? sys_root : "/sys";
    char block_dir[512];
    size_t slen = strlen(sys);
    if (slen >= 6 && strcmp(sys + slen - 6, "/block") == 0)
        snprintf(block_dir, sizeof block_dir, "%s", sys);
    else
        snprintf(block_dir, sizeof block_dir, "%s/block", sys);
    DIR *dir = opendir(block_dir);
    if (dir != NULL) {
        struct dirent *e;
        while ((e = readdir(dir)) != NULL && out->count < MR_ZRAM_MAX_DEVICES) {
            if (!mr_zram_name_is_device(e->d_name)) continue;
            mr_zram_pool_read_device(block_dir, e->d_name, &out->dev[out->count]);
            out->count++;
        }
        (void)closedir(dir);
    }
    char swaps_buf[512];
    const char *swaps = swaps_path;
    if (swaps == NULL) {
        snprintf(swaps_buf, sizeof swaps_buf, "/proc/swaps");
        swaps = swaps_buf;
    }
    (void)mr_zram_pool_parse_swaps(swaps, out);
    mr_zram_pool_summarize(out);
    return out->count > 0 ? 0 : -1;
}

static inline int mr_zram_pool_room(const struct mr_zram_pool *pool,
                                    uint64_t reserve_bytes,
                                    uint32_t min_ratio_centi,
                                    uint64_t *room_anon,
                                    uint64_t *room_logical,
                                    uint64_t *room_physical,
                                    int *unlimited)
{
    if (room_anon) *room_anon = 0;
    if (room_logical) *room_logical = 0;
    if (room_physical) *room_physical = 0;
    if (unlimited) *unlimited = 0;
    if (pool == NULL) return -1;
    uint64_t anon_max = 0, logical_max = 0, physical_total = 0;
    int any_unlimited = 0;
    for (int i = 0; i < pool->count; i++) {
        const struct mr_zram_dev *d = &pool->dev[i];
        if (!d->readable || !d->healthy) continue;
        if (min_ratio_centi > 0 && d->ratio_centi > 0 &&
            (uint32_t)d->ratio_centi < min_ratio_centi)
            continue;
        uint64_t logical = d->disksize > d->orig
                               ? (uint64_t)(d->disksize - d->orig) : 0;
        uint64_t anon = 0;
        if (d->limit > 0) {
            uint64_t physical = d->limit > d->used
                                    ? (uint64_t)(d->limit - d->used) : 0;
            if (physical > reserve_bytes) physical -= reserve_bytes;
            else physical = 0;
            physical_total += physical;
            if (d->in_swaps) {
                double ratio = (d->orig > 0 && d->compr > 0)
                                   ? (double)d->orig / (double)d->compr : 1.0;
                double anon_d = (double)physical * ratio;
                anon = anon_d >= (double)UINT64_MAX ? UINT64_MAX : (uint64_t)anon_d;
                if (anon > logical) anon = logical;
            }
        } else if (d->in_swaps) {
            any_unlimited = 1;
            anon = logical;
        }
        if (d->in_swaps) {
            if (logical > logical_max) logical_max = logical;
            if (anon > anon_max) anon_max = anon;
        }
    }
    if (room_anon) *room_anon = anon_max;
    if (room_logical) *room_logical = logical_max;
    if (room_physical) *room_physical = physical_total;
    if (unlimited) *unlimited = any_unlimited;
    return 0;
}

static inline const struct mr_zram_dev *mr_zram_pool_find(
    const struct mr_zram_pool *pool, const char *name)
{
    if (pool == NULL || name == NULL) return NULL;
    for (int i = 0; i < pool->count; i++)
        if (strcmp(pool->dev[i].name, name) == 0) return &pool->dev[i];
    return NULL;
}

static inline void mr_zram_pool_delta(const struct mr_zram_pool *before,
                                      const struct mr_zram_pool *after,
                                      struct mr_zram_delta *out)
{
    if (out == NULL) return;
    memset(out, 0, sizeof *out);
    if (before == NULL || after == NULL) return;
    out->orig = after->total_orig - before->total_orig;
    out->compr = after->total_compr - before->total_compr;
    out->used = after->total_used - before->total_used;
    out->max_used = after->total_max_used - before->total_max_used;
    out->failed_reads = after->total_failed_reads - before->total_failed_reads;
    out->failed_writes = after->total_failed_writes - before->total_failed_writes;
    if (out->failed_reads > 0 || out->failed_writes > 0)
        out->failed_increased = 1;
    for (int i = 0; i < after->count; i++) {
        const struct mr_zram_dev *a = &after->dev[i];
        const struct mr_zram_dev *b = mr_zram_pool_find(before, a->name);
        if (b == NULL) {
            out->devices_changed = 1;
            if (!a->healthy && (a->orig > 0 || a->used > 0))
                out->unhealthy_grew = 1;
            continue;
        }
        int grew = (a->orig > b->orig) || (a->used > b->used);
        if (!a->healthy || !b->healthy) {
            if (grew || a->failed_reads > b->failed_reads ||
                a->failed_writes > b->failed_writes)
                out->unhealthy_grew = 1;
        } else if (grew) {
            out->healthy_grew = 1;
        }
    }
    for (int i = 0; i < before->count; i++) {
        const struct mr_zram_dev *b = &before->dev[i];
        if (mr_zram_pool_find(after, b->name) == NULL)
            out->devices_changed = 1;
    }
}

#endif /* MEMREDUCT_ZRAM_STATS_H */
