/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Capacity ledger and reclaim-budget gate (Q18 line A).
 *
 * Read-only: this file opens /proc, /sys/fs/cgroup and /sys/block/zram0 files
 * for reading and writes nowhere. The ledger exists because single numbers
 * conflate four quantities that need different answers:
 *
 *   slot accounting vs physical occupancy (zram compresses swapped slots),
 *   resident vs swapped-out (AnonPages excludes pages already on swap),
 *   billed vs physical (cgroup memory.current vs kernel-side pools),
 *   cold estimate vs safely reclaimable (fractions + gates, not promises).
 *
 * The budget gate refuses or throttles on evidence, and reports every
 * simultaneously active bottleneck; PSI alone is never "the" bottleneck.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "capacity_ledger.h"
#include "zram_stats.h"

#define MR_CAP_READ_CAP 65536u

/* ------------------------------------------------------------------ util */

static int read_file(const char *path, char *buf, size_t cap)
{
    FILE *fh = fopen(path, "r");
    if (fh == NULL) return -1;
    size_t got = fread(buf, 1, cap - 1, fh);
    int failed = ferror(fh);
    fclose(fh);
    if (failed) return -1;
    buf[got] = '\0';
    return 0;
}

/* Parse "<key><sep><value>" (sep = space, tab or colon) and return 1 when the
 * key matched. Values are decimal; overflow saturates and rejects. */
static int line_key_u64(const char *line, const char *key, uint64_t *out)
{
    size_t klen = strlen(key);
    if (strncmp(line, key, klen) != 0) return 0;
    char sep = line[klen];
    if (sep != ' ' && sep != '\t' && sep != ':') return 0;
    const char *p = line + klen;
    while (*p == ' ' || *p == '\t' || *p == ':') p++;
    uint64_t value = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        if (value > (UINT64_MAX - 9u) / 10u) return 0;
        value = value * 10u + (uint64_t)(*p - '0');
        p++;
        digits++;
    }
    if (digits == 0) return 0;
    *out = value;
    return 1;
}

static uint64_t sat_add(uint64_t a, uint64_t b)
{
    if (a > UINT64_MAX - b) return UINT64_MAX;
    return a + b;
}

static uint64_t sat_sub(uint64_t a, uint64_t b)
{
    return a > b ? a - b : 0u;
}

/* value * centi / 10000 with overflow saturation. */
static uint64_t mul_frac(uint64_t value, uint32_t centi)
{
    if (centi == 0u || value == 0u) return 0u;
    if (value > UINT64_MAX / centi) return UINT64_MAX / 10000u;
    return value * centi / 10000u;
}

static uint64_t kib_to_bytes(uint64_t kib)
{
    if (kib > UINT64_MAX / 1024u) return UINT64_MAX;
    return kib * 1024u;
}

/* ----------------------------------------------------------------- meminfo */

static void parse_meminfo(const char *text, struct mr_cap_ledger *out)
{
    const char *p = text;
    while (*p != '\0') {
        uint64_t v = 0;
        if (line_key_u64(p, "MemTotal", &v)) out->total = kib_to_bytes(v);
        else if (line_key_u64(p, "MemFree", &v)) out->free_ram = kib_to_bytes(v);
        else if (line_key_u64(p, "MemAvailable", &v)) out->available = kib_to_bytes(v);
        else if (line_key_u64(p, "Cached", &v)) out->cached = kib_to_bytes(v);
        else if (line_key_u64(p, "Shmem", &v)) out->shmem = kib_to_bytes(v);
        else if (line_key_u64(p, "SReclaimable", &v)) out->sreclaimable = kib_to_bytes(v);
        else if (line_key_u64(p, "SUnreclaim", &v)) out->sunreclaim = kib_to_bytes(v);
        else if (line_key_u64(p, "Active(anon)", &v)) out->active_anon = kib_to_bytes(v);
        else if (line_key_u64(p, "Inactive(anon)", &v)) out->inactive_anon = kib_to_bytes(v);
        else if (line_key_u64(p, "Active(file)", &v)) out->active_file = kib_to_bytes(v);
        else if (line_key_u64(p, "Inactive(file)", &v)) out->inactive_file = kib_to_bytes(v);
        else if (line_key_u64(p, "AnonPages", &v)) out->anon_pages = kib_to_bytes(v);
        else if (line_key_u64(p, "Dirty", &v)) out->dirty = kib_to_bytes(v);
        else if (line_key_u64(p, "Writeback", &v)) out->writeback = kib_to_bytes(v);
        else if (line_key_u64(p, "Unevictable", &v)) out->unevictable = kib_to_bytes(v);
        else if (line_key_u64(p, "PageTables", &v)) out->page_tables = kib_to_bytes(v);
        else if (line_key_u64(p, "KernelStack", &v)) out->kernel_stack = kib_to_bytes(v);
        else if (line_key_u64(p, "SwapTotal", &v)) out->swap_total = kib_to_bytes(v);
        else if (line_key_u64(p, "SwapFree", &v)) out->swap_free = kib_to_bytes(v);
        else if (line_key_u64(p, "SwapCached", &v)) out->swap_cached = kib_to_bytes(v);
        while (*p != '\0' && *p != '\n') p++;
        if (*p == '\n') p++;
    }
}

/* -------------------------------------------------------------------- PSI */

/* Parse "avg10=12.34 ... total=1234" from one PSI line. */
static void psi_line_fields(const char *line, uint32_t *avg10_centi,
                            uint64_t *total_us)
{
    const char *a = strstr(line, "avg10=");
    if (a != NULL) {
        a += 6;
        uint64_t whole = 0;
        while (*a >= '0' && *a <= '9') {
            if (whole <= (UINT64_MAX - 9u) / 10u) whole = whole * 10u + (uint64_t)(*a - '0');
            a++;
        }
        uint64_t frac = 0;
        int fdigits = 0;
        if (*a == '.') {
            a++;
            while (*a >= '0' && *a <= '9' && fdigits < 2) {
                frac = frac * 10u + (uint64_t)(*a - '0');
                a++;
                fdigits++;
            }
        }
        while (fdigits < 2) { frac *= 10u; fdigits++; }
        *avg10_centi = (uint32_t)(whole * 100u + frac);
    }
    const char *t = strstr(line, "total=");
    if (t != NULL) {
        t += 6;
        uint64_t v = 0;
        while (*t >= '0' && *t <= '9') {
            if (v <= (UINT64_MAX - 9u) / 10u) v = v * 10u + (uint64_t)(*t - '0');
            t++;
        }
        *total_us = v;
    }
}

static void parse_psi(const char *text, struct mr_cap_ledger *out)
{
    const char *p = text;
    while (*p != '\0') {
        if (strncmp(p, "some", 4) == 0 &&
            (p[4] == ' ' || p[4] == '\t')) {
            psi_line_fields(p, &out->psi_some_avg10_centi, &out->psi_some_total_us);
        } else if (strncmp(p, "full", 4) == 0 &&
                   (p[4] == ' ' || p[4] == '\t')) {
            psi_line_fields(p, &out->psi_full_avg10_centi, &out->psi_full_total_us);
        }
        while (*p != '\0' && *p != '\n') p++;
        if (*p == '\n') p++;
    }
}

/* ------------------------------------------------------------------ vmstat */

static void parse_vmstat(const char *text, struct mr_cap_ledger *out)
{
    const char *p = text;
    while (*p != '\0') {
        uint64_t v = 0;
        if (line_key_u64(p, "pswpin", &v)) out->pswpin = v;
        else if (line_key_u64(p, "pswpout", &v)) out->pswpout = v;
        else if (line_key_u64(p, "pgmajfault", &v)) out->pgmajfault = v;
        while (*p != '\0' && *p != '\n') p++;
        if (*p == '\n') p++;
    }
}

/* ------------------------------------------------------------------ swaps */

static int split_tokens(char *line, char *tok[], int max)
{
    int n = 0;
    char *p = line;
    while (*p != '\0' && n < max) {
        while (*p == ' ' || *p == '\t') p++;
        if (*p == '\0' || *p == '\n') break;
        tok[n++] = p;
        while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\n') p++;
        if (*p != '\0') *p++ = '\0';
    }
    return n;
}

static int token_u64(const char *s, uint64_t *out)
{
    char *end = NULL;
    unsigned long long v = strtoull(s, &end, 10);
    if (end == s || *end != '\0') return 0;
    *out = (uint64_t)v;
    return 1;
}

/* /proc/swaps rows: name [type size used priority]. A name containing spaces
 * arrives split; tokens N-4..N-1 are always type/size/used/priority, so the
 * leading tokens reconstruct the name (joined with single spaces). */
static void parse_swaps(char *text, struct mr_cap_ledger *out)
{
    char *tok[16];
    char *line = text;
    while (line != NULL && *line != '\0') {
        char *next = strchr(line, '\n');
        if (next != NULL) *next = '\0';
        int n = split_tokens(line, tok, 16);
        if (n >= 5) {
            uint64_t size = 0, used = 0;
            long prio = 0;
            if (token_u64(tok[n - 3], &size) && token_u64(tok[n - 2], &used) &&
                out->swap_devices < MR_CAP_MAX_SWAP_DEVICES) {
                struct mr_cap_swap_dev *d = &out->swap[out->swap_devices];
                memset(d, 0, sizeof(*d));
                prio = strtol(tok[n - 1], NULL, 10);
                d->size = size;
                d->used = used;
                d->priority = (int32_t)prio;
                d->is_zram = strstr(tok[0], "zram") != NULL ? 1 : 0;
                /* Rebuild the name from the leading tokens. */
                size_t pos = 0;
                for (int i = 0; i + 4 < n && pos + 1 < MR_CAP_PATH_BYTES; i++) {
                    size_t len = strlen(tok[i]);
                    if (i > 0 && pos + 1 < MR_CAP_PATH_BYTES) d->name[pos++] = ' ';
                    if (len >= MR_CAP_PATH_BYTES - pos) len = MR_CAP_PATH_BYTES - pos - 1;
                    memcpy(d->name + pos, tok[i], len);
                    pos += len;
                }
                d->name[pos] = '\0';
                out->swap_devices++;
            }
        }
        line = (next != NULL) ? next + 1 : NULL;
    }
}

/* ------------------------------------------------------------------- zram */

static int parse_u64_file(const char *text, uint64_t *out)
{
    const char *p = text;
    while (*p == ' ' || *p == '\t' || *p == '\n') p++;
    uint64_t v = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        if (v > (UINT64_MAX - 9u) / 10u) return 0;
        v = v * 10u + (uint64_t)(*p - '0');
        p++;
        digits++;
    }
    if (digits == 0) return 0;
    *out = v;
    return 1;
}

/* mm_stat line: orig compr mem_used mem_limit mem_used_max ... (bytes). The
 * R8 high-water gate needs column 5 (mem_used_max); columns 6+ (same_pages,
 * pages_compacted, huge_pages) are ignored. */
static void parse_mm_stat(const char *line, struct mr_cap_ledger *out)
{
    unsigned long long orig = 0, compr = 0, used = 0, limit = 0, max_used = 0;
    int fields = sscanf(line, "%llu %llu %llu %llu %llu",
                        &orig, &compr, &used, &limit, &max_used);
    if (fields >= 3) {
        out->zram_orig_data = (uint64_t)orig;
        out->zram_compr_data = (uint64_t)compr;
        out->zram_mem_used = (uint64_t)used;
    }
    if (fields >= 5) {
        out->zram_max_used = (uint64_t)max_used;
    }
    /* R8-R1 (B2): the high-water gate needs column 5 (mem_used_max). A
     * truncated or corrupt mm_stat used to leave zram_max_used at 0 and
     * quietly skip the gate; now the ledger records the evidence as missing
     * so the anonymous budget is refused instead of running unmonitored. */
    if (fields < 5) {
        out->missing |= MR_CAP_MISSING_ZRAM;
    }
}

/* ------------------------------------------------------------- cgroup top */

static void parse_cgroup_currents(const char *root, struct mr_cap_ledger *out,
                                  char *buf, size_t cap, uint32_t *ok_mask)
{
    static const char *const names[3] = {
        "/sys/fs/cgroup/system.slice/memory.current",
        "/sys/fs/cgroup/user.slice/memory.current",
        "/sys/fs/cgroup/init.scope/memory.current"
    };
    uint64_t *targets[3] = {
        &out->cgroup_system_current,
        &out->cgroup_user_current,
        &out->cgroup_init_current
    };
    for (int i = 0; i < 3; i++) {
        char path[512];
        snprintf(path, sizeof(path), "%s%s", root, names[i]);
        if (read_file(path, buf, cap) == 0 && parse_u64_file(buf, targets[i])) {
            *ok_mask |= (1u << i);
        }
    }
    if (*ok_mask != 0x7u) out->missing |= MR_CAP_MISSING_CGROUPS;
}

/* ------------------------------------------------------------------ read */

int mr_cap_ledger_read(const char *root, struct mr_cap_ledger *out)
{
    if (out == NULL) return -1;
    if (root == NULL) root = "";
    static char buf[MR_CAP_READ_CAP];
    memset(out, 0, sizeof(*out));

    char path[512];

    /* meminfo */
    snprintf(path, sizeof(path), "%s/proc/meminfo", root);
    int have_total = 0;
    if (read_file(path, buf, sizeof(buf)) == 0) {
        parse_meminfo(buf, out);
        have_total = (out->total != 0 && out->available != 0);
    }
    if (!have_total) out->missing |= MR_CAP_MISSING_MEMINFO;

    /* PSI */
    snprintf(path, sizeof(path), "%s/proc/pressure/memory", root);
    if (read_file(path, buf, sizeof(buf)) != 0 ||
        strstr(buf, "some") == NULL) {
        out->missing |= MR_CAP_MISSING_PSI;
    } else {
        parse_psi(buf, out);
    }

    /* vmstat (mutable buffer for tokenising) */
    snprintf(path, sizeof(path), "%s/proc/vmstat", root);
    if (read_file(path, buf, sizeof(buf)) != 0) {
        out->missing |= MR_CAP_MISSING_VMSTAT;
    } else {
        parse_vmstat(buf, out);
    }

    /* swaps (mutable buffer for tokenising) */
    snprintf(path, sizeof(path), "%s/proc/swaps", root);
    if (read_file(path, buf, sizeof(buf)) != 0) {
        out->missing |= MR_CAP_MISSING_SWAPS;
    } else {
        parse_swaps(buf, out);
    }

    /* zram: read every zramN through the shared multi-device reader. */
    {
        char sys_root[512], swaps_path[512];
        snprintf(sys_root, sizeof(sys_root), "%s/sys", root);
        snprintf(swaps_path, sizeof(swaps_path), "%s/proc/swaps", root);
        struct mr_zram_pool pool;
        int pool_ok = mr_zram_pool_read(sys_root, swaps_path, &pool) == 0;
        if (pool_ok && pool.any_readable) {
            out->zram_present = 1;
            out->zram_device_count = (uint32_t)pool.count;
            out->zram_healthy_count = (uint32_t)pool.healthy_count;
            out->zram_unhealthy_count = (uint32_t)pool.unhealthy_count;
            out->zram_swap_healthy_count = (uint32_t)pool.healthy_swap_count;
            out->zram_swap_unhealthy_count = (uint32_t)pool.unhealthy_swap_count;
            out->zram_total_disksize = (uint64_t)pool.total_disksize;
            out->zram_total_orig = (uint64_t)pool.total_orig;
            out->zram_total_compr = (uint64_t)pool.total_compr;
            out->zram_total_used = (uint64_t)pool.total_used;
            out->zram_total_max_used = (uint64_t)pool.total_max_used;
            out->zram_swap_size = (uint64_t)pool.swap_zram_size_kb * 1024u;
            out->zram_swap_used = (uint64_t)pool.swap_zram_used_kb * 1024u;
            out->zram_room_anon = (uint64_t)pool.healthy_room_anon;
            out->zram_room_physical = (uint64_t)pool.healthy_room_physical;
            out->zram_room_logical = (uint64_t)pool.healthy_room_logical;
            out->zram_unlimited = (uint32_t)pool.healthy_unlimited;
            const struct mr_zram_dev *d = mr_zram_pool_find(&pool, "zram0");
            if (d == NULL || !d->readable) {
                for (int i = 0; i < pool.count; i++) {
                    if (pool.dev[i].readable) { d = &pool.dev[i]; break; }
                }
            }
            if (d != NULL && d->readable) {
                out->zram_disksize = (uint64_t)d->disksize;
                out->zram_orig_data = (uint64_t)d->orig;
                out->zram_compr_data = (uint64_t)d->compr;
                out->zram_mem_used = (uint64_t)d->used;
                out->zram_max_used = (uint64_t)d->max_used;
            }
        } else {
            snprintf(path, sizeof(path), "%s/sys/block/zram0/disksize", root);
            int have_disksize = 0;
            if (read_file(path, buf, sizeof(buf)) == 0)
                have_disksize = parse_u64_file(buf, &out->zram_disksize);
            snprintf(path, sizeof(path), "%s/sys/block/zram0/mm_stat", root);
            int have_mmstat = 0;
            if (read_file(path, buf, sizeof(buf)) == 0) {
                const char *nl = strchr(buf, '\n');
                size_t len = (nl != NULL) ? (size_t)(nl - buf) : strlen(buf);
                char mmline[256];
                if (len >= sizeof(mmline)) len = sizeof(mmline) - 1;
                memcpy(mmline, buf, len);
                mmline[len] = '\0';
                parse_mm_stat(mmline, out);
                have_mmstat = (out->zram_mem_used != 0 || out->zram_orig_data != 0);
            }
            if (have_disksize && have_mmstat) out->zram_present = 1;
            else out->missing |= MR_CAP_MISSING_ZRAM;
        }
    }

    /* top-level cgroups */
    {
        uint32_t ok_mask = 0;
        parse_cgroup_currents(root, out, buf, sizeof(buf), &ok_mask);
    }

    return 0;
}

int mr_cap_cgroup_scope_stat(const char *dir, uint64_t *current,
                             uint64_t *swap_out, uint64_t *anon, uint64_t *file)
{
    if (dir == NULL || current == NULL) return -1;
    static char buf[MR_CAP_READ_CAP];
    char path[512];

    snprintf(path, sizeof(path), "%s/memory.current", dir);
    if (read_file(path, buf, sizeof(buf)) != 0 ||
        !parse_u64_file(buf, current)) {
        return -1;
    }
    if (swap_out != NULL) {
        *swap_out = 0;
        snprintf(path, sizeof(path), "%s/memory.swap.current", dir);
        if (read_file(path, buf, sizeof(buf)) == 0) {
            (void)parse_u64_file(buf, swap_out);
        }
    }
    if (anon != NULL) *anon = 0;
    if (file != NULL) *file = 0;
    if (anon != NULL || file != NULL) {
        snprintf(path, sizeof(path), "%s/memory.stat", dir);
        if (read_file(path, buf, sizeof(buf)) == 0) {
            const char *p = buf;
            while (*p != '\0') {
                uint64_t v = 0;
                if (anon != NULL && line_key_u64(p, "anon", &v)) *anon = v;
                else if (file != NULL && line_key_u64(p, "file", &v)) *file = v;
                while (*p != '\0' && *p != '\n') p++;
                if (*p == '\n') p++;
            }
        }
    }
    return 0;
}

/* ---------------------------------------------------------------- config */

void mr_cap_config_default(struct mr_cap_config *cfg)
{
    if (cfg == NULL) return;
    cfg->psi_refuse_centi = 1200u;          /* 12% some avg10: measured guard band */
    cfg->psi_throttle_centi = 800u;         /* 8%: ADR-0009 guard threshold */
    cfg->avail_floor_bytes = 512ull * 1024ull * 1024ull;
    cfg->zram_slots_gate_centi = 9950u;     /* 99.5% of zram slots in use */
    cfg->zram_high_water_gate_centi = 9000u; /* 90% mm_stat mem_used_max/disksize */
    cfg->file_cold_fraction_centi = 6000u;  /* 60% of cold file estimate */
    cfg->slab_reclaim_fraction_centi = 5000u;
    cfg->anon_cold_fraction_centi = 2500u;  /* only a quarter of Inact(anon) */
    cfg->throttle_max_bytes = 256ull * 1024ull * 1024ull;
    cfg->dirty_flag_bytes = 64ull * 1024ull * 1024ull;
}

/* ---------------------------------------------------------------- budget */

int mr_cap_budget_query(const struct mr_cap_ledger *led,
                        const struct mr_cap_config *cfg,
                        struct mr_cap_budget *out)
{
    if (led == NULL || cfg == NULL || out == NULL) return -1;
    memset(out, 0, sizeof(*out));

    /* Candidate classes, computed before gating so reports can show what
     * would exist under better conditions versus what is allowed now. */
    uint64_t file_raw = sat_add(led->active_file, led->inactive_file);
    uint64_t dirty_wb = sat_add(led->dirty, led->writeback);
    out->file_cold_bytes = sat_sub(file_raw, dirty_wb);
    out->file_safe_bytes = mul_frac(out->file_cold_bytes,
                                    cfg->file_cold_fraction_centi);
    out->slab_safe_bytes = mul_frac(led->sreclaimable,
                                    cfg->slab_reclaim_fraction_centi);
    out->anon_cold_bytes = mul_frac(led->inactive_anon,
                                    cfg->anon_cold_fraction_centi);

    /* zram slot occupancy and remaining squash room.  Multiple zram devices
     * (for example zram0 + zram1) must not overwrite each other: report the
     * highest slot occupancy across all zram swap rows so a full secondary
     * device gates the anonymous budget.  zram_room_bytes stays the zram0
     * physical room from mm_stat; it is NOT a sum of logical free space from
     * different zram devices. */
    uint32_t zram_slots_max_centi = 0u;
    for (uint32_t i = 0; i < led->swap_devices; i++) {
        if (!led->swap[i].is_zram || led->swap[i].size == 0u) continue;
        uint64_t used = led->swap[i].used;
        uint64_t full = (used > UINT64_MAX / 10000u)
                            ? 10000u
                            : (used * 10000u) / led->swap[i].size;
        if (full > 10000u) full = 10000u;
        if ((uint32_t)full > zram_slots_max_centi)
            zram_slots_max_centi = (uint32_t)full;
    }
    out->zram_slots_used_centi = zram_slots_max_centi;
    out->zram_room_bytes = sat_sub(led->zram_disksize, led->zram_mem_used);
    out->zram_room_anon_bytes = led->zram_device_count > 0u
                                    ? led->zram_room_anon
                                    : out->zram_room_bytes;
    out->zram_unhealthy_devices = led->zram_swap_unhealthy_count;

    /* R8 (B4): zram pool high-water occupancy and disk-swap headroom. Both
     * are evidence about whether pushing MORE anonymous pages out of RAM is
     * safe; neither is derivable from the current pool size alone. */
    if (led->zram_device_count > 0u) {
        out->zram_high_water_centi =
            (led->zram_total_disksize != 0u && led->zram_total_max_used != 0u)
                ? (uint32_t)((led->zram_total_max_used * 10000u) /
                             led->zram_total_disksize)
                : 0u;
    } else {
        out->zram_high_water_centi =
            (led->zram_disksize != 0u && led->zram_max_used != 0u)
                ? (uint32_t)((led->zram_max_used * 10000u) / led->zram_disksize)
                : 0u;
    }
    out->disk_swap_full_centi = 0u;
    for (uint32_t i = 0; i < led->swap_devices; i++) {
        if (led->swap[i].is_zram || led->swap[i].size == 0u) continue;
        uint32_t full = (uint32_t)((led->swap[i].used * 10000u) / led->swap[i].size);
        if (full > out->disk_swap_full_centi) {
            out->disk_swap_full_centi = full;
        }
    }

    /* Net physical gain per logical byte pushed into zram at the observed
     * ratio: room * (orig - compr) / orig, computed in per-mille steps to
     * stay inside 64-bit math. Unknown ratio -> no anon-squash budget. */
    uint64_t ratio_orig = led->zram_device_count > 0u ? led->zram_total_orig
                                                       : led->zram_orig_data;
    uint64_t ratio_compr = led->zram_device_count > 0u ? led->zram_total_compr
                                                        : led->zram_compr_data;
    int ratio_ok = (ratio_orig != 0u && ratio_compr != 0u &&
                    ratio_orig > ratio_compr);
    if (ratio_ok) {
        uint64_t k = ((ratio_orig - ratio_compr) * 1000u) / ratio_orig;
        out->zram_net_gain_bytes = (out->zram_room_anon_bytes * k) / 1000u;
    }

    out->psi_some_centi = led->psi_some_avg10_centi;
    out->avail_floor_bytes = cfg->avail_floor_bytes;

    /* Gate 1: evidence. Without meminfo or PSI the gate cannot verify any
     * claim about safety, so it refuses rather than guesses. */
    uint32_t refuse_bits = 0;
    uint32_t bn_bits = 0;
    int gate_anon = 0;

    if ((led->missing & (MR_CAP_MISSING_MEMINFO | MR_CAP_MISSING_PSI)) != 0u) {
        refuse_bits |= MR_CAP_RR_MISSING;
    }

    /* Gate 2: PSI band (not the only bottleneck, just one of them). */
    int throttle_mode = 0;
    if (led->psi_some_avg10_centi >= cfg->psi_refuse_centi) {
        refuse_bits |= MR_CAP_RR_PSI_HIGH;
        bn_bits |= MR_CAP_BN_PSI;
    } else if (led->psi_some_avg10_centi >= cfg->psi_throttle_centi) {
        throttle_mode = 1;
        bn_bits |= MR_CAP_BN_PSI;
    }

    /* Gate 3: MemAvailable floor. */
    if (led->available <= cfg->avail_floor_bytes) {
        refuse_bits |= MR_CAP_RR_AVAIL_FLOOR;
        bn_bits |= MR_CAP_BN_AVAIL_FLOOR;
    }

    /* Advisory bottlenecks: reported, never silently ignored. */
    if (dirty_wb >= cfg->dirty_flag_bytes) bn_bits |= MR_CAP_BN_DIRTY;
    if (led->zram_present != 0u &&
        out->zram_slots_used_centi >= cfg->zram_slots_gate_centi) {
        bn_bits |= MR_CAP_BN_ZRAM_SLOTS;
        gate_anon = 1;
    }
    if (led->zram_device_count > 0u &&
        (led->zram_swap_unhealthy_count > 0u || led->zram_swap_healthy_count == 0u)) {
        bn_bits |= MR_CAP_BN_ZRAM_UNHEALTHY;
        gate_anon = 1;
    }
    if (!ratio_ok || led->zram_present == 0u) {
        bn_bits |= MR_CAP_BN_ZRAM_RATIO;
        gate_anon = 1;
    }
    /* R8 (B4): zram pool high-water near disksize, or a disk swap device
     * nearly full — both refuse the ANONYMOUS budget (advanced reclaim).
     * File-page reclaim stays eligible: it never lands on swap. */
    uint64_t hw_max = led->zram_device_count > 0u ? led->zram_total_max_used
                                                   : led->zram_max_used;
    uint64_t hw_disksize = led->zram_device_count > 0u ? led->zram_total_disksize
                                                       : led->zram_disksize;
    if (led->zram_present != 0u && hw_disksize != 0u &&
        (out->zram_high_water_centi >= cfg->zram_high_water_gate_centi ||
         hw_max == 0u)) {
        /* R8-R1 (B2): a truncated mm_stat leaves mem_used_max at 0 — the
         * high water is then UNKNOWN, which refuses the anonymous budget
         * exactly like a measured 90%+ would. */
        bn_bits |= MR_CAP_BN_ZRAM_HIGH_WATER;
        gate_anon = 1;
    }
    if (out->disk_swap_full_centi >= 9500u) {
        bn_bits |= MR_CAP_BN_DISK_SWAP_NEAR_FULL;
        gate_anon = 1;
    }
    /* R8-R1 (B1): unreadable /proc/swaps means the swap picture is UNKNOWN.
     * Unknown is not safe: the anonymous budget is refused with an explicit
     * bottleneck instead of running against unseen swap pressure. Note the
     * ledger still knows which swap DEVICES exist from /sys reads, but the
     * occupancy/live-pressure evidence they carry is what is missing. */
    if ((led->missing & MR_CAP_MISSING_SWAPS) != 0u) {
        bn_bits |= MR_CAP_BN_SWAP_TELEMETRY;
        gate_anon = 1;
    }

    out->bottleneck_bits = bn_bits;

    if (refuse_bits != 0u) {
        out->cls = MR_CAP_REFUSE;
        out->refuse_reason_bits = refuse_bits;
        out->total_safe_bytes = 0u;
        return 0;
    }

    uint64_t base = sat_add(out->file_safe_bytes, out->slab_safe_bytes);
    if (throttle_mode) {
        out->cls = MR_CAP_THROTTLE_FILE_ONLY;
        out->total_safe_bytes = (base > cfg->throttle_max_bytes)
                                    ? cfg->throttle_max_bytes : base;
    } else {
        out->cls = MR_CAP_ALLOW;
        out->total_safe_bytes = gate_anon
            ? base
            : sat_add(base, out->anon_cold_bytes);
    }

    if (out->total_safe_bytes == 0u) {
        out->cls = MR_CAP_REFUSE;
        out->refuse_reason_bits = MR_CAP_RR_NOTHING;
    }
    return 0;
}

/* --------------------------------------------------------- accounting */

uint64_t mr_cap_kernel_gap_bytes(const struct mr_cap_ledger *led)
{
    if (led == NULL) return 0u;
    uint64_t used = sat_sub(led->total, led->available);
    uint64_t cgroups = sat_add(sat_add(led->cgroup_system_current,
                                       led->cgroup_user_current),
                               led->cgroup_init_current);
    return sat_sub(used, cgroups);
}

uint64_t mr_cap_swapped_receipt_bytes(const struct mr_cap_ledger *led)
{
    if (led == NULL) return 0u;
    uint64_t disk_swap = 0u;
    for (uint32_t i = 0; i < led->swap_devices; i++) {
        if (!led->swap[i].is_zram) {
            disk_swap = sat_add(disk_swap, kib_to_bytes(led->swap[i].used));
        }
    }
    uint64_t zram_used = led->zram_device_count > 0u ? led->zram_total_used
                                                      : led->zram_mem_used;
    return sat_add(disk_swap, zram_used);
}

/* ------------------------------------------------------------- names */

const char *mr_cap_class_name(int cls)
{
    switch (cls) {
    case MR_CAP_REFUSE: return "refuse";
    case MR_CAP_THROTTLE_FILE_ONLY: return "throttle_file_only";
    case MR_CAP_ALLOW: return "allow";
    default: return "unknown";
    }
}

const char *mr_cap_bottleneck_name(uint32_t bit)
{
    switch (bit) {
    case MR_CAP_BN_PSI: return "psi";
    case MR_CAP_BN_ZRAM_SLOTS: return "zram_slots";
    case MR_CAP_BN_AVAIL_FLOOR: return "avail_floor";
    case MR_CAP_BN_DIRTY: return "dirty_inflight";
    case MR_CAP_BN_ZRAM_RATIO: return "zram_ratio_unknown";
    case MR_CAP_BN_ZRAM_HIGH_WATER: return "zram_high_water";
    case MR_CAP_BN_DISK_SWAP_NEAR_FULL: return "disk_swap_near_full";
    case MR_CAP_BN_SWAP_TELEMETRY: return "swap_telemetry_unavailable";
    case MR_CAP_BN_ZRAM_UNHEALTHY: return "zram_unhealthy";
    default: return "unknown";
    }
}

const char *mr_cap_refuse_reason_name(uint32_t bit)
{
    switch (bit) {
    case MR_CAP_RR_PSI_HIGH: return "psi_above_refuse";
    case MR_CAP_RR_MISSING: return "evidence_missing";
    case MR_CAP_RR_AVAIL_FLOOR: return "available_below_floor";
    case MR_CAP_RR_NOTHING: return "no_candidate";
    default: return "unknown";
    }
}

const char *mr_cap_missing_name(uint32_t bit)
{
    switch (bit) {
    case MR_CAP_MISSING_MEMINFO: return "meminfo";
    case MR_CAP_MISSING_PSI: return "psi";
    case MR_CAP_MISSING_VMSTAT: return "vmstat";
    case MR_CAP_MISSING_SWAPS: return "swaps";
    case MR_CAP_MISSING_ZRAM: return "zram";
    case MR_CAP_MISSING_CGROUPS: return "cgroups";
    default: return "unknown";
    }
}
