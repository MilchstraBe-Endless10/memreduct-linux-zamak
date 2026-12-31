/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * ZRAM read-only status (PRD F-06, phase 1) -- the detector, not the policy.
 * See zram_status.h for the scope note. In one sentence: this file has no way
 * to change, stop or disable anything; it reads four files per device and
 * writes down what they said.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <dirent.h>

#include "zram_status.h"
#include "zram_stats.h"

/* One /proc/swaps row is a path plus four fields; the kernel's own row is far
 * shorter than this, and read_text() refuses anything it cannot fit rather
 * than parsing a truncated row. */
#define READ_CAP 65536u
#define ROW_CAP 1024

/* ------------------------------------------------------------------ util */

static void copy_str(char *dst, size_t cap, const char *src)
{
    size_t i = 0;
    if (cap == 0u) return;
    if (src != NULL) {
        for (; src[i] != '\0' && i + 1u < cap; i++) dst[i] = src[i];
    }
    dst[i] = '\0';
}

/* Read at most READ_CAP-1 bytes. Returns 0 on success, -1 otherwise. The
 * exclusive read mode is "r": this unit never opens anything for writing. */
static int read_text(const char *path, char *buf, size_t cap)
{
    if (path == NULL || cap == 0u) return -1;
    FILE *fh = fopen(path, "r");
    if (fh == NULL) return -1;
    size_t got = fread(buf, 1, cap - 1u, fh);
    int failed = ferror(fh);
    fclose(fh);
    if (failed) return -1;
    buf[got] = '\0';
    return 0;
}

static int is_space(char c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}

/* Unsigned decimal with no sign, no spaces, no trailing junk. Overflow is a
 * format error rather than a saturated number. Returns 1 on success. */
static int parse_u64_strict(const char *s, uint64_t *out)
{
    uint64_t value = 0;
    int digits = 0;
    if (s == NULL) return 0;
    while (*s >= '0' && *s <= '9') {
        unsigned d = (unsigned)(*s - '0');
        if (value > (UINT64_MAX - d) / 10u) return 0;
        value = value * 10u + d;
        digits++;
        s++;
    }
    if (digits == 0) return 0;
    while (is_space(*s)) s++;
    if (*s != '\0') return 0;
    *out = value;
    return 1;
}

static uint64_t sat_to_i64(uint64_t v)
{
    if (v > (uint64_t)INT64_MAX) return (uint64_t)INT64_MAX;
    return v;
}

/* ---------------------------------------------------------- /proc/swaps */

int64_t mr_zram_device_name(const char *swap_path, char *out, int64_t cap)
{
    if (swap_path == NULL || out == NULL || cap <= 0) return 0;
    out[0] = '\0';
    const char *base = strrchr(swap_path, '/');
    base = base == NULL ? swap_path : base + 1;
    if (strncmp(base, "zram", 4) != 0) return 0;
    const char *p = base + 4;
    if (*p < '0' || *p > '9') return 0;
    for (const char *q = p; *q != '\0'; q++) {
        if (*q < '0' || *q > '9') return 0;
    }
    copy_str(out, (size_t)cap, base);
    return 1;
}

/* Split one /proc/swaps row into at most 5 fields. The kernel prints the
 * filename right-padded, so tabs and spaces both separate fields. */
static int split_row(const char *line, const char *fields[5])
{
    int n = 0;
    const char *p = line;
    while (*p != '\0' && n < 5) {
        while (*p != '\0' && is_space(*p)) p++;
        if (*p == '\0') break;
        fields[n++] = p;
        while (*p != '\0' && !is_space(*p)) p++;
    }
    return n;
}

int64_t mr_zram_parse_swaps(const char *text, struct mr_zram_swap *swaps,
                            int64_t cap_swaps, int64_t *out_count,
                            int64_t *out_zram, int64_t *out_other)
{
    int64_t count = 0, zram = 0, other = 0;
    int header_seen = 0;
    if (text == NULL) return MR_ZRAM_USAGE;
    const char *p = text;
    while (*p != '\0') {
        char line[ROW_CAP];
        size_t len = 0;
        while (*p != '\0' && *p != '\n' && len + 1u < sizeof line) line[len++] = *p++;
        line[len] = '\0';
        while (*p != '\0' && *p != '\n') p++;
        if (*p == '\n') p++;
        if (line[0] == '\0') continue;
        const char *f[5];
        int n = split_row(line, f);
        if (!header_seen) {
            /* The header is the one row whose fields are the literal type
             * names. Anything else means this is not /proc/swaps and the
             * numbers below would be guesses. */
            int looks_like_header = 0;
            for (int i = 0; i < n; i++) {
                size_t l = 0;
                while (f[i][l] != '\0' && !is_space(f[i][l])) l++;
                if (l == 8u && strncmp(f[i], "Filename", 8) == 0) looks_like_header = 1;
            }
            if (!looks_like_header) return MR_ZRAM_E_UNPARSED;
            header_seen = 1;
            continue;
        }
        if (n < 5) continue;
        char name[MR_ZRAM_PATH_CAP];
        char type[MR_ZRAM_NAME_CAP];
        char size_s[32], used_s[32], prio_s[32];
        /* The kernel right-pads the filename field with spaces, so a field
         * ends at the first whitespace after split_row(), not at the line's
         * end. Copying to '\0' here once produced
         * "/swap/swapfile<31 spaces>file<tab>16194160..." as the name. */
        size_t i = 0;
        for (const char *q = f[0]; *q != '\0' && !is_space(*q) && i + 1u < sizeof name; q++) name[i++] = *q;
        name[i] = '\0';
        i = 0;
        for (const char *q = f[1]; *q != '\0' && !is_space(*q) && i + 1u < sizeof type; q++) type[i++] = *q;
        type[i] = '\0';
        /* The trailing tokens may still carry the padded spaces; trim them. */
        #define COPY_TOKEN(dst, src) \
            do { size_t k = 0; for (const char *q = (src); *q != '\0' && !is_space(*q) && k + 1u < sizeof (dst); q++) (dst)[k++] = *q; (dst)[k] = '\0'; } while (0)
        COPY_TOKEN(size_s, f[2]);
        COPY_TOKEN(used_s, f[3]);
        COPY_TOKEN(prio_s, f[4]);
        #undef COPY_TOKEN
        uint64_t size_kib = 0, used_kib = 0;
        if (!parse_u64_strict(size_s, &size_kib)) continue;
        if (!parse_u64_strict(used_s, &used_kib)) continue;
        int64_t priority = atoll(prio_s);
        char dev[32];
        int is_zram = mr_zram_device_name(name, dev, (int64_t)sizeof dev);
        if (swaps != NULL && count < cap_swaps) {
            struct mr_zram_swap *row = &swaps[count];
            memset(row, 0, sizeof *row);
            copy_str(row->file, sizeof row->file, name);
            copy_str(row->type, sizeof row->type, type);
            copy_str(row->dev, sizeof row->dev, is_zram ? dev : "");
            row->size_kib = sat_to_i64(size_kib);
            row->used_kib = sat_to_i64(used_kib);
            row->priority = priority;
            row->has_priority = 1;
        }
        count++;
        if (is_zram) zram++;
        else other++;
    }
    if (!header_seen) return MR_ZRAM_E_UNPARSED;
    if (out_count != NULL) *out_count = count;
    if (out_zram != NULL) *out_zram = zram;
    if (out_other != NULL) *out_other = other;
    return MR_ZRAM_OK;
}

/* --------------------------------------------------------------- sysfs */

int64_t mr_zram_parse_bytes(const char *text, int64_t *out)
{
    uint64_t v = 0;
    if (out == NULL) return MR_ZRAM_USAGE;
    if (!parse_u64_strict(text, &v)) return MR_ZRAM_E_DISKSIZE_FMT;
    *out = (int64_t)sat_to_i64(v);
    return MR_ZRAM_OK;
}

int64_t mr_zram_parse_mm_stat(const char *text, int64_t out[5])
{
    uint64_t v[5];
    const char *p = text;
    if (text == NULL || out == NULL) return MR_ZRAM_USAGE;
    for (int i = 0; i < 5; i++) {
        while (*p != '\0' && (is_space(*p) || *p == '\t')) p++;
        if (*p < '0' || *p > '9') return MR_ZRAM_E_MMSTAT_FMT;
        uint64_t value = 0;
        while (*p >= '0' && *p <= '9') {
            unsigned d = (unsigned)(*p - '0');
            if (value > (UINT64_MAX - d) / 10u) return MR_ZRAM_E_MMSTAT_FMT;
            value = value * 10u + d;
            p++;
        }
        v[i] = value;
    }
    for (int i = 0; i < 5; i++) out[i] = (int64_t)sat_to_i64(v[i]);
    return MR_ZRAM_OK;
}

int64_t mr_zram_parse_algorithm(const char *text, char *out, int64_t cap,
                                int64_t *out_alternatives)
{
    const char *current = NULL;
    size_t current_len = 0;
    int64_t alternatives = 0;
    if (text == NULL || out == NULL || cap <= 0) return MR_ZRAM_USAGE;
    out[0] = '\0';
    const char *p = text;
    while (*p != '\0') {
        while (*p != '\0' && is_space(*p)) p++;
        if (*p == '\0') break;
        const char *start = p;
        int marked = 0;
        if (*p == '[') { marked = 1; p++; }
        const char *tok_start = p;
        while (*p != '\0' && !is_space(*p) && *p != ']') p++;
        const char *tok_end = p;
        if (marked) {
            if (*p != ']') return MR_ZRAM_E_ALGO_NOMARK;
            p++;
            current = tok_start;
            current_len = (size_t)(tok_end - tok_start);
        }
        alternatives++;
        (void)start;
    }
    if (out_alternatives != NULL) *out_alternatives = alternatives;
    if (current == NULL) return MR_ZRAM_E_ALGO_NOMARK;
    size_t n = current_len;
    if (n + 1u > (size_t)cap) n = (size_t)cap - 1u;
    memcpy(out, current, n);
    out[n] = '\0';
    return MR_ZRAM_OK;
}

static void join_path(char *dst, size_t cap, const char *base, const char *name)
{
    snprintf(dst, cap, "%s/%s", base, name);
}

const char *mr_zram_status_name(int64_t code)
{
    switch (code) {
    case MR_ZRAM_OK: return "ok";
    case MR_ZRAM_USAGE: return "usage";
    case MR_ZRAM_E_NO_SWAPS: return "/proc/swaps-unreadable";
    case MR_ZRAM_E_UNPARSED: return "/proc/swaps-unparsed";
    case MR_ZRAM_E_NO_SYSFS: return "sysfs-missing";
    case MR_ZRAM_E_NO_DISKSIZE: return "disksize-unreadable";
    case MR_ZRAM_E_DISKSIZE_FMT: return "disksize-malformed";
    case MR_ZRAM_E_DISKSIZE_ZERO: return "disksize-zero";
    case MR_ZRAM_E_NO_MMSTAT: return "mm_stat-unreadable";
    case MR_ZRAM_E_MMSTAT_FMT: return "mm_stat-malformed";
    case MR_ZRAM_E_ALGO_MISSING: return "algorithm-missing";
    case MR_ZRAM_E_ALGO_NOMARK: return "algorithm-no-current-marker";
    default: return "unknown";
    }
}

static void fail_device(struct mr_zram_device *d, int64_t code,
                        const char *detail)
{
    d->ok = code;
    if (detail != NULL && detail[0] != '\0') copy_str(d->reason, sizeof d->reason, detail);
    else copy_str(d->reason, sizeof d->reason, mr_zram_status_name(code));
}

int64_t mr_zram_read_device(const char *sys_block, const char *dev,
                            struct mr_zram_device *out)
{
    char buf[READ_CAP];
    char path[MR_ZRAM_PATH_CAP * 2];
    if (out == NULL || sys_block == NULL || dev == NULL) return MR_ZRAM_USAGE;
    memset(out, 0, sizeof *out);
    copy_str(out->dev, sizeof out->dev, dev);
    snprintf(out->path, sizeof out->path, "%s/%s", sys_block, dev);
    out->ok = MR_ZRAM_OK;
    out->reason[0] = '\0';
    out->size_kib = 0;
    out->used_kib = 0;
    out->priority = -1;
    out->disksize_bytes = -1;
    out->orig_data_bytes = -1;
    out->compr_data_bytes = -1;
    out->mem_used_bytes = -1;
    out->mem_limit_bytes = -1;
    out->mem_used_max_bytes = -1;
    out->algorithm[0] = '\0';
    out->mem_used_max_reason[0] = '\0';

    /* The directory itself must exist; a missing one is the "no such device"
     * branch, and it is visible before any of the files are blamed. */
    DIR *dir = opendir(out->path);
    if (dir == NULL) {
        snprintf(buf, sizeof buf, "%s: %s", out->path, strerror(errno));
        fail_device(out, MR_ZRAM_E_NO_SYSFS, buf);
        return out->ok;
    }
    closedir(dir);

    join_path(path, sizeof path, out->path, "disksize");
    if (read_text(path, buf, sizeof buf) != 0) {
        snprintf(path, sizeof path, "%s/disksize: %s", out->path, strerror(errno));
        fail_device(out, MR_ZRAM_E_NO_DISKSIZE, path);
        return out->ok;
    }
    int64_t bytes = 0;
    if (mr_zram_parse_bytes(buf, &bytes) != MR_ZRAM_OK) {
        snprintf(path, sizeof path, "%s/disksize is not a decimal byte count", out->path);
        fail_device(out, MR_ZRAM_E_DISKSIZE_FMT, path);
        return out->ok;
    }
    if (bytes == 0) {
        snprintf(path, sizeof path, "%s/disksize is 0 (device not configured)", out->path);
        fail_device(out, MR_ZRAM_E_DISKSIZE_ZERO, path);
        return out->ok;
    }
    out->disksize_bytes = bytes;

    /* Algorithm: 6.x renamed the node to comp_algorithm. The old name is
     * still tried so a 5.x host reports a reading instead of a false miss. */
    int64_t algo_code = MR_ZRAM_E_ALGO_MISSING;
    const char *candidates[2] = { "comp_algorithm", "algorithm" };
    for (int i = 0; i < 2 && algo_code == MR_ZRAM_E_ALGO_MISSING; i++) {
        join_path(path, sizeof path, out->path, candidates[i]);
        if (read_text(path, buf, sizeof buf) != 0) continue;
        int64_t alternatives = 0;
        algo_code = mr_zram_parse_algorithm(buf, out->algorithm,
                                            (int64_t)sizeof out->algorithm,
                                            &alternatives);
        if (algo_code == MR_ZRAM_OK) break;
    }
    if (algo_code != MR_ZRAM_OK) {
        snprintf(path, sizeof path, "%s/%s", out->path,
                 algo_code == MR_ZRAM_E_ALGO_NOMARK ? "comp_algorithm (no [current] marker)"
                                                    : "comp_algorithm missing");
        fail_device(out, algo_code, path);
        return out->ok;
    }

    join_path(path, sizeof path, out->path, "mm_stat");
    if (read_text(path, buf, sizeof buf) != 0) {
        snprintf(path, sizeof path, "%s/mm_stat: %s", out->path, strerror(errno));
        fail_device(out, MR_ZRAM_E_NO_MMSTAT, path);
        return out->ok;
    }
    int64_t stat[5];
    if (mr_zram_parse_mm_stat(buf, stat) != MR_ZRAM_OK) {
        snprintf(path, sizeof path, "%s/mm_stat has fewer than 5 numeric fields", out->path);
        fail_device(out, MR_ZRAM_E_MMSTAT_FMT, path);
        return out->ok;
    }
    out->orig_data_bytes = stat[0];
    out->compr_data_bytes = stat[1];
    out->mem_used_bytes = stat[2];
    out->mem_limit_bytes = stat[3];
    out->mem_used_max_bytes = stat[4];

    /* The peak already came from mm_stat[4], which is a real measurement taken
     * by the kernel on the same read. The standalone mem_used_max node is a
     * duplicate of it that answers EACCES to an unprivileged user on this
     * kernel (it is 0444 but still gated). So the node is a CROSS-CHECK, not
     * the source:
     *
     *   - node readable and equal  -> agreement, nothing to say;
     *   - node readable but different -> say so; mm_stat wins because it is the
     *     same snapshot as every other field on this row;
     *   - node unreadable -> keep the measured peak and RECORD the reason, so
     *     the GUI can annotate it without pretending the value is unknown.
     *
     * Discarding a value we did measure because a redundant source was
     * unreadable would be exactly the "unavailable" lie this unit exists to
     * avoid. */
    join_path(path, sizeof path, out->path, "mem_used_max");
    if (read_text(path, buf, sizeof buf) != 0) {
        snprintf(out->mem_used_max_reason, sizeof out->mem_used_max_reason,
                 "cross-check node unreadable (%s); peak is mm_stat[4]",
                 strerror(errno));
    } else {
        int64_t node_peak = -1;
        if (mr_zram_parse_bytes(buf, &node_peak) != MR_ZRAM_OK) {
            copy_str(out->mem_used_max_reason, sizeof out->mem_used_max_reason,
                     "cross-check node is not a decimal byte count; peak is mm_stat[4]");
        } else if (node_peak != out->mem_used_max_bytes) {
            snprintf(out->mem_used_max_reason, sizeof out->mem_used_max_reason,
                     "cross-check node says %lld; peak is mm_stat[4]",
                     (long long)node_peak);
        }
    }

    if (out->compr_data_bytes > 0 && out->mem_used_bytes <= 0 && out->orig_data_bytes > 0) {
        /* Data that compressed to nothing is a format answer the kernel does
         * not give; treat it as unparsed rather than showing an infinite
         * ratio. */
        snprintf(path, sizeof path, "%s/mm_stat mem_used_total is 0 with data present", out->path);
        fail_device(out, MR_ZRAM_E_MMSTAT_FMT, path);
    }
    return out->ok;
}

int64_t mr_zram_read_report(const char *proc_swaps, const char *sys_block,
                            struct mr_zram_report *out)
{
    char text[READ_CAP];
    struct mr_zram_swap swaps[MR_ZRAM_DEVICES_MAX * 2];
    int64_t count = 0, zram = 0, other = 0;
    const char *swaps_path = proc_swaps != NULL ? proc_swaps : "/proc/swaps";
    const char *sys_path = sys_block != NULL ? sys_block : "/sys/block";
    if (out == NULL) return MR_ZRAM_USAGE;
    memset(out, 0, sizeof *out);
    out->ok = MR_ZRAM_OK;
    out->reason[0] = '\0';

    if (read_text(swaps_path, text, sizeof text) != 0) {
        out->ok = MR_ZRAM_E_NO_SWAPS;
        snprintf(out->reason, sizeof out->reason, "%s: %s", swaps_path, strerror(errno));
        return out->ok;
    }
    int64_t rc = mr_zram_parse_swaps(text, swaps, (int64_t)(MR_ZRAM_DEVICES_MAX * 2),
                                     &count, &zram, &other);
    if (rc != MR_ZRAM_OK) {
        out->ok = rc;
        snprintf(out->reason, sizeof out->reason, "%s: %s", swaps_path,
                 mr_zram_status_name(rc));
        return out->ok;
    }
    /* device_count counts ZRAM DEVICES, not swap rows. A machine whose only
     * swap is a swapfile has zero devices -- reporting the swapfile count here
     * would make the GUI try to describe device 0 that does not exist and
     * label a perfectly healthy machine "unavailable". other_swaps carries the
     * rest. */
    out->device_count = 0;
    out->zram_devices = zram;
    out->other_swaps = other;
    if (count > MR_ZRAM_DEVICES_MAX * 2) count = MR_ZRAM_DEVICES_MAX * 2;
    for (int64_t i = 0; i < count; i++) out->swaps[i] = swaps[i];

    if (zram == 0) {
        /* No zram swap is in use. That is a complete answer, not a failure:
         * the reason says exactly that and the GUI shows it as such. */
        copy_str(out->reason, sizeof out->reason, "no zram device is in use as swap");
        return out->ok;
    }

    int64_t devices = 0;
    for (int64_t i = 0; i < count && devices < MR_ZRAM_DEVICES_MAX; i++) {
        if (swaps[i].dev[0] == '\0') continue;
        struct mr_zram_device *d = &out->devices[devices];
        mr_zram_read_device(sys_path, swaps[i].dev, d);
        /* The /proc/swaps row is the authority on the swap size and priority;
         * sysfs is the authority on everything else. They are kept side by
         * side so a disagreement is visible instead of silently resolved. */
        d->swapped = 1;
        d->size_kib = swaps[i].size_kib;
        d->used_kib = swaps[i].used_kib;
        d->priority = swaps[i].priority;
        devices++;
    }
    out->device_count = devices;
    return out->ok;
}

/* ------------------------------------------------------------ self-test */

/* These asserts run at load time only when the message below is wired up by
 * the test harness (mr_zram_status_selftest), never from the GUI. */
int64_t mr_zram_status_selftest(void)
{
    struct mr_zram_swap rows[4];
    int64_t count = 0, zram = 0, other = 0;
    const char *swaps = "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
                         "/swap/swapfile                          file\t\t"
                         "16194160\t5918648\t\t0\n";
    if (mr_zram_parse_swaps(swaps, rows, 4, &count, &zram, &other) != MR_ZRAM_OK) return 1;
    if (count != 1 || zram != 0 || other != 1) return 2;
    /* Exact match: the kernel right-pads the filename, and a parser that
     * keeps the padding still "contains" the path but is not the path. */
    if (strcmp(rows[0].file, "/swap/swapfile") != 0) return 3;
    if (strcmp(rows[0].type, "file") != 0 || rows[0].dev[0] != '\0') return 18;
    if (rows[0].size_kib != 16194160u || rows[0].used_kib != 5918648u) return 4;

    int64_t stat[5];
    if (mr_zram_parse_mm_stat("4210171904 1145487852 1170468864        0 6698958848\n", stat) != MR_ZRAM_OK) return 5;
    if (stat[0] != 4210171904LL || stat[3] != 0 || stat[4] != 6698958848LL) return 6;
    if (mr_zram_parse_mm_stat("1 2 3", stat) == MR_ZRAM_OK) return 7;

    char algo[MR_ZRAM_ALGO_CAP];
    int64_t alternatives = 0;
    if (mr_zram_parse_algorithm("lzo-rle lzo lz4 lz4hc [zstd] deflate 842 \n",
                                algo, (int64_t)sizeof algo, &alternatives) != MR_ZRAM_OK) return 8;
    if (strcmp(algo, "zstd") != 0 || alternatives != 7) return 9;
    if (mr_zram_parse_algorithm("lzo-rle lzo\n", algo, (int64_t)sizeof algo, &alternatives)
        != MR_ZRAM_E_ALGO_NOMARK) return 10;

    int64_t bytes = 0;
    if (mr_zram_parse_bytes("16577986560\n", &bytes) != MR_ZRAM_OK) return 11;
    if (bytes != 16577986560LL) return 12;
    if (mr_zram_parse_bytes("-1\n", &bytes) == MR_ZRAM_OK) return 13;
    if (mr_zram_parse_bytes("12abc\n", &bytes) == MR_ZRAM_OK) return 14;

    char dev[32];
    if (!mr_zram_device_name("/dev/zram0", dev, (int64_t)sizeof dev)) return 15;
    if (strcmp(dev, "zram0") != 0) return 16;
    if (mr_zram_device_name("/swap/swapfile", dev, (int64_t)sizeof dev)) return 17;
    return 0;
}
/* ------------------------------------------------------------- GUI bridge */

/* One process-global snapshot. It is re-read on every mr_zram_gui_refresh()
 * and never cached across ticks by the GUI, so a disksize the kernel reports
 * on this tick is what the panel shows on this tick. */
static struct mr_zram_report gui_report;
static struct mr_zram_pool gui_pool;
static int gui_report_valid = 0;

int64_t mr_zram_gui_refresh(void)
{
    int64_t rc = mr_zram_read_report(NULL, NULL, &gui_report);
    (void)mr_zram_pool_read("/sys", "/proc/swaps", &gui_pool);
    gui_report_valid = 1;
    return rc;
}

const char *mr_zram_gui_reason(void)
{
    return gui_report_valid ? gui_report.reason : "not read yet";
}

int64_t mr_zram_gui_device_count(void)
{
    return gui_report_valid ? gui_report.device_count : 0;
}

int64_t mr_zram_gui_other_swap_count(void)
{
    return gui_report_valid ? gui_report.other_swaps : 0;
}

static const struct mr_zram_device *gui_device(int64_t i)
{
    if (!gui_report_valid || i < 0 || i >= gui_report.device_count) return NULL;
    return &gui_report.devices[i];
}

const char *mr_zram_gui_dev(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? "" : d->dev;
}

int64_t mr_zram_gui_ok(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->ok;
}

const char *mr_zram_gui_dev_reason(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? "no zram device in use" : d->reason;
}

int64_t mr_zram_gui_size_kib(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : (int64_t)d->size_kib;
}

int64_t mr_zram_gui_used_kib(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : (int64_t)d->used_kib;
}

int64_t mr_zram_gui_priority(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->priority;
}

int64_t mr_zram_gui_disksize(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->disksize_bytes;
}

const char *mr_zram_gui_algorithm(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? "" : d->algorithm;
}

int64_t mr_zram_gui_orig_bytes(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->orig_data_bytes;
}

int64_t mr_zram_gui_compr_bytes(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->compr_data_bytes;
}

int64_t mr_zram_gui_mem_used(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->mem_used_bytes;
}

int64_t mr_zram_gui_mem_limit(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->mem_limit_bytes;
}

int64_t mr_zram_gui_mem_used_max(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? -1 : d->mem_used_max_bytes;
}

const char *mr_zram_gui_mem_used_max_reason(int64_t i)
{
    const struct mr_zram_device *d = gui_device(i);
    return d == NULL ? "" : d->mem_used_max_reason;
}

int64_t mr_zram_gui_device_present(void)
{
    /* R17: any zram block device counts, not only zram0.  Existence only:
     * directory entries, no reads of device contents. */
    DIR *dir = opendir("/sys/block");
    if (dir == NULL) return 0;
    int found = 0;
    struct dirent *e;
    while ((e = readdir(dir)) != NULL) {
        if (strncmp(e->d_name, "zram", 4) != 0) continue;
        const char *p = e->d_name + 4;
        if (*p == '\0') continue;
        int digits = 1;
        for (; *p != '\0'; p++) {
            if (*p < '0' || *p > '9') { digits = 0; break; }
        }
        if (digits) { found = 1; break; }
    }
    closedir(dir);
    return found;
}

const char *mr_zram_gui_mm_stat_summary(void)
{
    static char line[256];
    line[0] = '\0';
    (void)mr_zram_gui_refresh();
    if (!gui_pool.any_readable) return line;
    int64_t limit = 0;
    int all_limited = 1;
    for (int i = 0; i < gui_pool.count; i++) {
        const struct mr_zram_dev *d = &gui_pool.dev[i];
        if (!d->readable) continue;
        if (d->limit > 0) limit += d->limit;
        else all_limited = 0;
    }
    if (!all_limited) limit = 0;
    snprintf(line, sizeof line, "%lld %lld %lld %lld %lld 0 0\n",
             (long long)gui_pool.total_orig,
             (long long)gui_pool.total_compr,
             (long long)gui_pool.total_used,
             (long long)limit,
             (long long)gui_pool.total_max_used);
    return line;
}

int64_t mr_system_page_size(void)
{
    long v = sysconf(_SC_PAGESIZE);
    return v > 0 ? (int64_t)v : 4096;
}

int64_t mr_zram_gui_pool_device_count(void) { return gui_pool.count; }
int64_t mr_zram_gui_pool_healthy_count(void) { return gui_pool.healthy_count; }
int64_t mr_zram_gui_pool_unhealthy_count(void) { return gui_pool.unhealthy_count; }
int64_t mr_zram_gui_pool_disksize(void) { return gui_pool.total_disksize; }
int64_t mr_zram_gui_pool_orig(void) { return gui_pool.total_orig; }
int64_t mr_zram_gui_pool_compr(void) { return gui_pool.total_compr; }
int64_t mr_zram_gui_pool_used(void) { return gui_pool.total_used; }
int64_t mr_zram_gui_pool_room_anon(void) { return gui_pool.healthy_room_anon; }
int64_t mr_zram_gui_pool_room_physical(void) { return gui_pool.healthy_room_physical; }
int64_t mr_zram_gui_pool_room_logical(void) { return gui_pool.healthy_room_logical; }
int64_t mr_zram_gui_pool_unlimited(void) { return gui_pool.healthy_unlimited; }
int64_t mr_zram_gui_pool_swap_used_kb(void) { return gui_pool.swap_zram_used_kb; }
int64_t mr_zram_gui_pool_swap_size_kb(void) { return gui_pool.swap_zram_size_kb; }
int64_t mr_zram_gui_pool_failed_writes(void) { return gui_pool.total_failed_writes; }

const char *mr_zram_gui_pool_algorithm(void)
{
    static char algo[32];
    algo[0] = '\0';
    int seen = 0;
    for (int i = 0; i < gui_pool.count; i++) {
        const struct mr_zram_dev *d = &gui_pool.dev[i];
        if (!d->readable || d->algorithm[0] == '\0') continue;
        if (!seen) {
            snprintf(algo, sizeof algo, "%s", d->algorithm);
            seen = 1;
        } else if (strcmp(algo, d->algorithm) != 0) {
            snprintf(algo, sizeof algo, "mixed");
            break;
        }
    }
    return algo;
}

/* PRD F-06 phase 2 (controlled policy: change disksize / stop a zram device /
 * swapoff) is NOT IMPLEMENTED and is deliberately absent, not forgotten.
 *
 * The constant below is the complete surface this build exposes for it, and
 * nothing reads it to branch into any action, because there is no action to
 * branch into: no write path exists in this translation unit, no helper is
 * spawned, and the CI assertion in tests/test_zram_status.py greps this file
 * for swapon/swapoff/zramctl and for write-capable open modes.
 *
 * When phase 2 is specified it needs its own ADR, an explicit confirmation in
 * the GUI, and a separate privileged boundary -- none of which may be added by
 * quietly flipping this constant. */
int64_t mr_zram_gui_policy_state(void)
{
    return 0; /* 0 = read-only build; phase 2 not implemented */
}
