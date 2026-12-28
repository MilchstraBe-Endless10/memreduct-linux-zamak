/* SPDX-License-Identifier: GPL-3.0-or-later
 * R17 unified product clean engine.  See product_clean.h. */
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

#include "product_clean.h"
#include "balance_exec.h"
#include "anon_reclaim.h"
#include "zram_stats.h"

#define MIB (1024ull * 1024ull)
#define GIB (1024ull * MIB)
#define PAGE_BYTES 4096ull
#define PC_MAX_SCOPES 128
#define PC_PATH_MAX 256
#define PC_LABEL_MAX 128

struct pc_scope {
    char rel[PC_PATH_MAX];
    char label[PC_LABEL_MAX];
    int64_t current;
    int64_t anon;
    int64_t file;
    int64_t active_file;
    int64_t inactive_file;
    int64_t active_anon;
    int64_t inactive_anon;
    int64_t refault_file;
    int64_t refault_anon;
    int64_t swap_current;
    int64_t local_psi;
    int file_batches;
    int anon_batches;
    int file_done;
    int anon_done;
    int used_file;
    int used_anon;
    int enrolled;
    int protected_reason;
};

struct pc_machine {
    int64_t mem_total;
    int64_t mem_available;
    int64_t mem_free;
    int64_t cached;
    int64_t anon_pages;
    int64_t swap_free;
    int64_t active_file;
    int64_t inactive_file;
    int64_t active_anon;
    int64_t inactive_anon;
    int64_t sreclaimable;
    int64_t dirty;
    int64_t writeback;
    int64_t psi_some_centi;
    int64_t pswpin;
    int64_t pswpout;
    int64_t refault_anon;
    int64_t refault_file;
    int64_t disk_swap_used_bytes;
    int64_t zram_swap_used_bytes;
    struct mr_zram_pool zram;
};

struct pc_scope_stats {
    int readable;
    int64_t current;
    int64_t anon;
    int64_t file;
    int64_t active_file;
    int64_t inactive_file;
    int64_t active_anon;
    int64_t inactive_anon;
    int64_t refault_file;
    int64_t refault_anon;
    int64_t swap_current;
    int64_t local_psi;
};

struct pc_state {
    int active;
    int finished;
    int cancelled;
    struct mr_pc_config cfg;
    struct mr_pc_result res;
    struct pc_scope scopes[PC_MAX_SCOPES];
    int scope_count;
    int enrollment_required;
    struct mr_pc_action action;
    int have_action;
    int phase_done;
    int anon_blocked;
    char anon_block_reason[64];
    char stop[64];
    int64_t start_ms;
    int64_t psi_before;
    int64_t psi_peak;
    int64_t mem_available_before;
    int64_t mem_available_peak;
    int64_t pswpin_last;
    int64_t pswpout_last;
    int64_t swap_sample_ms;
    int64_t swap_in_rate;
    int64_t swap_out_rate;
    int64_t refault_anon_last;
    int64_t refault_file_last;
    int64_t file_requested_total;
    int64_t anon_requested_total;
    int64_t file_budget;
    int64_t anon_budget;
    int64_t max_request;
    uint32_t max_batches;
    int allow_anon;
    int64_t target;
    int64_t last_action_kind;
    int64_t last_action_scope;
    int64_t last_action_requested;
    int64_t last_action_accepted;
    int64_t last_action_observed_file;
    int64_t last_action_observed_anon;
    int64_t last_action_zram_orig_delta;
    int64_t last_action_zram_compr_delta;
    int64_t last_action_zram_used_delta;
    int64_t last_action_disk_swap_delta;
    int64_t last_action_swap_in;
    int64_t last_action_swap_out;
    int64_t last_action_refault_anon;
    int64_t last_action_refault_file;
    int64_t last_action_psi_before;
    int64_t last_action_psi_after;
    int64_t last_action_psi_peak;
    int64_t last_action_scope_anon_before;
    int64_t last_action_scope_anon_after;
    int64_t last_action_scope_file_before;
    int64_t last_action_scope_file_after;
    int64_t last_action_scope_swap_before;
    int64_t last_action_scope_swap_after;
    int64_t last_action_scope_psi_before;
    int64_t last_action_scope_psi_after;
    int64_t last_action_scope_psi_peak;
};

static struct pc_state pc;

static void pc_copy(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) return;
    if (src == NULL) { dst[0] = '\0'; return; }
    size_t n = strlen(src);
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

static int64_t pc_now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void pc_sleep_ms(int64_t ms)
{
    if (ms <= 0) return;
    struct timespec ts;
    ts.tv_sec = (time_t)(ms / 1000);
    ts.tv_nsec = (long)((ms % 1000) * 1000000L);
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {}
}

static int pc_read_text(const char *path, char *buf, size_t cap)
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

static int64_t pc_meminfo_kib(const char *text, const char *key)
{
    size_t n = strlen(key);
    for (const char *line = text; line != NULL && *line != '\0'; ) {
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
        const char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return -1;
}

static int64_t pc_parse_psi_some_centi(const char *path)
{
    char text[1024];
    if (pc_read_text(path, text, sizeof text) != 0) return -1;
    const char *line = strstr(text, "some ");
    if (line == NULL) return -1;
    const char *p = strstr(line, "avg10=");
    if (p == NULL) return -1;
    char *end = NULL;
    double v = strtod(p + 6, &end);
    if (end == p + 6 || v < 0.0 || v > 100.0) return -1;
    return (int64_t)(v * 100.0 + 0.5);
}

static int64_t pc_vmstat_value(const char *text, const char *key)
{
    size_t n = strlen(key);
    for (const char *line = text; line != NULL && *line != '\0'; ) {
        if (strncmp(line, key, n) == 0 && line[n] == ' ') {
            return strtoll(line + n + 1, NULL, 10);
        }
        const char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return -1;
}

static int pc_read_machine(struct pc_machine *m)
{
    if (m == NULL) return -1;
    memset(m, 0, sizeof *m);
    char text[16384];
    if (pc_read_text("/proc/meminfo", text, sizeof text) != 0) return -1;
    m->mem_total = pc_meminfo_kib(text, "MemTotal");
    m->mem_available = pc_meminfo_kib(text, "MemAvailable");
    m->mem_free = pc_meminfo_kib(text, "MemFree");
    m->cached = pc_meminfo_kib(text, "Cached");
    m->anon_pages = pc_meminfo_kib(text, "AnonPages");
    m->swap_free = pc_meminfo_kib(text, "SwapFree");
    m->active_file = pc_meminfo_kib(text, "Active(file)");
    m->inactive_file = pc_meminfo_kib(text, "Inactive(file)");
    m->active_anon = pc_meminfo_kib(text, "Active(anon)");
    m->inactive_anon = pc_meminfo_kib(text, "Inactive(anon)");
    m->sreclaimable = pc_meminfo_kib(text, "SReclaimable");
    m->dirty = pc_meminfo_kib(text, "Dirty");
    m->writeback = pc_meminfo_kib(text, "Writeback");
    m->psi_some_centi = pc_parse_psi_some_centi("/proc/pressure/memory");
    if (pc_read_text("/proc/vmstat", text, sizeof text) == 0) {
        m->pswpin = pc_vmstat_value(text, "pswpin");
        m->pswpout = pc_vmstat_value(text, "pswpout");
        m->refault_anon = pc_vmstat_value(text, "workingset_refault_anon");
        m->refault_file = pc_vmstat_value(text, "workingset_refault_file");
    }
    (void)mr_zram_pool_read("/sys", "/proc/swaps", &m->zram);
    m->disk_swap_used_bytes = m->zram.swap_disk_used_kb * 1024;
    m->zram_swap_used_bytes = m->zram.swap_zram_used_kb * 1024;
    return m->mem_total > 0 && m->mem_available >= 0 ? 0 : -1;
}

static const char *pc_scope_root(void)
{
    static char root[512];
    const char *session = mr_bal_exec_session_root();
    if (session != NULL && session[0] == '/') {
        snprintf(root, sizeof root, "%s/app.slice", session);
    } else {
        unsigned long uid = (unsigned long)getuid();
        snprintf(root, sizeof root,
                 "/sys/fs/cgroup/user.slice/user-%lu.slice/user@%lu.service/app.slice",
                 uid, uid);
    }
    return root;
}

static int pc_read_scope_stats(const char *root, const char *rel,
                               struct pc_scope_stats *out)
{
    memset(out, 0, sizeof *out);
    out->current = out->anon = out->file = out->active_file = -1;
    out->inactive_file = out->active_anon = out->inactive_anon = -1;
    out->refault_file = out->refault_anon = out->swap_current = -1;
    out->local_psi = -1;
    int fd = mr_bal_exec_open_scope_rel(root, rel);
    if (fd < 0) return -1;
    int stat_fd = openat(fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (stat_fd >= 0) {
        char text[8192];
        ssize_t got = read(stat_fd, text, sizeof text - 1);
        (void)close(stat_fd);
        if (got > 0) {
            text[got] = '\0';
            for (char *line = text; *line != '\0'; ) {
                char key[64];
                long long v = 0;
                if (sscanf(line, "%63s %lld", key, &v) == 2) {
                    if (strcmp(key, "anon") == 0) out->anon = v;
                    else if (strcmp(key, "file") == 0) out->file = v;
                    else if (strcmp(key, "active_file") == 0) out->active_file = v;
                    else if (strcmp(key, "inactive_file") == 0) out->inactive_file = v;
                    else if (strcmp(key, "active_anon") == 0) out->active_anon = v;
                    else if (strcmp(key, "inactive_anon") == 0) out->inactive_anon = v;
                    else if (strcmp(key, "workingset_refault_file") == 0) out->refault_file = v;
                    else if (strcmp(key, "workingset_refault_anon") == 0) out->refault_anon = v;
                }
                char *nl = strchr(line, '\n');
                line = nl ? nl + 1 : NULL;
            }
        }
    }
    int cur_fd = openat(fd, "memory.current", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (cur_fd >= 0) {
        char text[64];
        ssize_t got = read(cur_fd, text, sizeof text - 1);
        (void)close(cur_fd);
        if (got > 0) {
            text[got] = '\0';
            out->current = strtoll(text, NULL, 10);
        }
    }
    int sw_fd = openat(fd, "memory.swap.current", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (sw_fd >= 0) {
        char text[64];
        ssize_t got = read(sw_fd, text, sizeof text - 1);
        (void)close(sw_fd);
        if (got > 0) {
            text[got] = '\0';
            out->swap_current = strtoll(text, NULL, 10);
        }
    }
    int psi_fd = openat(fd, "memory.pressure", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (psi_fd >= 0) {
        char text[512];
        ssize_t got = read(psi_fd, text, sizeof text - 1);
        (void)close(psi_fd);
        if (got > 0) {
            text[got] = '\0';
            const char *line = strstr(text, "some ");
            const char *p = line ? strstr(line, "avg10=") : NULL;
            if (p != NULL) {
                double v = strtod(p + 6, NULL);
                if (v >= 0.0 && v <= 100.0)
                    out->local_psi = (int64_t)(v * 100.0 + 0.5);
            }
        }
    }
    (void)close(fd);
    out->readable = (out->current >= 0 && out->anon >= 0 && out->file >= 0) ? 1 : 0;
    return out->readable ? 0 : -1;
}

static int pc_self_rel(char *out, size_t cap)
{
    out[0] = '\0';
    FILE *f = fopen("/proc/self/cgroup", "re");
    if (f == NULL) return -1;
    char line[1024];
    while (fgets(line, sizeof line, f) != NULL) {
        if (strncmp(line, "0::", 3) != 0) continue;
        char *nl = strchr(line, '\n');
        if (nl) *nl = '\0';
        const char *rel = line + 3;
        const char *marker = strstr(rel, "/app.slice/");
        if (marker) rel = marker + strlen("/app.slice/");
        else if (rel[0] == '/') rel++;
        pc_copy(out, cap, rel);
        break;
    }
    (void)fclose(f);
    return out[0] ? 0 : -1;
}

static void pc_scan_scopes(void)
{
    pc.scope_count = 0;
    const char *root = pc_scope_root();
    static char names[PC_MAX_SCOPES * PC_PATH_MAX];
    int64_t count = mr_bal_exec_list_scopes_tree(root, (uint32_t)getuid(),
                                                 names, (uint32_t)sizeof names);
    char self_rel[PC_PATH_MAX];
    self_rel[0] = '\0';
    (void)pc_self_rel(self_rel, sizeof self_rel);
    for (int64_t i = 0; i < count && pc.scope_count < PC_MAX_SCOPES; i++) {
        const char *rel = mr_bal_exec_tree_scope_name(i);
        if (rel == NULL || rel[0] == '\0') continue;
        struct pc_scope *s = &pc.scopes[pc.scope_count];
        memset(s, 0, sizeof *s);
        pc_copy(s->rel, sizeof s->rel, rel);
        const char *base = strrchr(rel, '/');
        base = base ? base + 1 : rel;
        pc_copy(s->label, sizeof s->label, base);
        struct pc_scope_stats st;
        if (pc_read_scope_stats(root, rel, &st) != 0) {
            s->protected_reason = 5;
            pc.res.protected_scopes_skipped++;
        } else {
            s->current = st.current;
            s->anon = st.anon;
            s->file = st.file;
            s->active_file = st.active_file;
            s->inactive_file = st.inactive_file;
            s->active_anon = st.active_anon;
            s->inactive_anon = st.inactive_anon;
            s->refault_file = st.refault_file;
            s->refault_anon = st.refault_anon;
            s->swap_current = st.swap_current;
            s->local_psi = st.local_psi;
            if (self_rel[0] != '\0' && strcmp(rel, self_rel) == 0) {
                s->protected_reason = 1;
                pc.res.self_cgroup_skipped++;
            } else if (strstr(rel, "dsh-") != NULL ||
                       strstr(rel, "mrl-") != NULL ||
                       strstr(rel, "app-r9-") != NULL) {
                s->protected_reason = 2;
                pc.res.protected_scopes_skipped++;
            } else if (s->current < (int64_t)(16ull * MIB)) {
                s->protected_reason = 4;
                pc.res.protected_scopes_skipped++;
            }
        }
        pc.scope_count++;
    }
    pc.res.scopes_scanned = (uint64_t)pc.scope_count;
}

static void pc_set_stop(const char *stop)
{
    pc_copy(pc.stop, sizeof pc.stop, stop);
    pc_copy(pc.res.stop, sizeof pc.res.stop, stop);
}

static void pc_update_peaks(const struct pc_machine *m)
{
    if (m->mem_available > pc.mem_available_peak)
        pc.mem_available_peak = m->mem_available;
    if (m->psi_some_centi > pc.psi_peak)
        pc.psi_peak = m->psi_some_centi;
}

static void pc_update_swap_rate(const struct pc_machine *m)
{
    int64_t now = pc_now_ms();
    int64_t dt = now - pc.swap_sample_ms;
    if (dt < 500) return;
    if (m->pswpin >= pc.pswpin_last && m->pswpout >= pc.pswpout_last) {
        pc.swap_in_rate = (m->pswpin - pc.pswpin_last) * 1000 / dt;
        pc.swap_out_rate = (m->pswpout - pc.pswpout_last) * 1000 / dt;
    } else {
        pc.swap_in_rate = 0;
        pc.swap_out_rate = 0;
    }
    pc.pswpin_last = m->pswpin;
    pc.pswpout_last = m->pswpout;
    pc.swap_sample_ms = now;
}

static int64_t pc_target_gap(const struct pc_machine *m)
{
    if (pc.target <= 0) return 0;
    if (m->mem_available >= pc.target) return 0;
    return pc.target - m->mem_available;
}

static int pc_choose_action(void)
{
    struct pc_machine m;
    if (pc_read_machine(&m) != 0) {
        pc_set_stop("telemetry_missing");
        pc.phase_done = 1;
        return 0;
    }
    pc_update_peaks(&m);
    pc_update_swap_rate(&m);
    if (pc.target > 0 && m.mem_available >= pc.target) {
        pc.res.target_met = 1;
        pc_set_stop("target_met");
        pc.phase_done = 1;
        return 0;
    }
    if (m.psi_some_centi >= 2500) {
        pc_set_stop("pressure_baseline");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.res.batches >= pc.max_batches) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    if ((int64_t)pc.res.requested_bytes >= pc.max_request) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    int64_t gap = pc_target_gap(&m);
    int64_t min_file = pc.cfg.mode == MR_PC_DEEP ? 4 * (int64_t)MIB : 8 * (int64_t)MIB;
    int64_t min_anon = pc.cfg.mode == MR_PC_DEEP ? 8 * (int64_t)MIB : 16 * (int64_t)MIB;

    /* File phase: cold inactive file pages first. */
    for (;;) {
        int best = -1;
        int64_t best_score = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            struct pc_scope *s = &pc.scopes[i];
            if (s->protected_reason != 0 || s->file_done || s->file_batches >= 4)
                continue;
            if (pc.enrollment_required && !s->enrolled) continue;
            if (s->inactive_file < min_file) { s->file_done = 1; continue; }
            if (s->active_file > 0 && s->inactive_file < s->active_file / 8)
                continue;
            if (s->local_psi >= 2000) continue;
            int64_t score = s->inactive_file;
            if (s->local_psi > 800) score /= 2;
            if (score > best_score) { best_score = score; best = i; }
        }
        if (best < 0) break;
        struct pc_scope *s = &pc.scopes[best];
        int64_t remaining_file = pc.file_budget - pc.file_requested_total;
        int64_t remaining_max = pc.max_request - (int64_t)pc.res.requested_bytes;
        int64_t request = s->inactive_file * 25 / 100;
        int64_t cap = 32 * (int64_t)MIB;
        if (request > cap) request = cap;
        if (gap > 0 && request > gap) request = gap;
        if (request > remaining_file) request = remaining_file;
        if (request > remaining_max) request = remaining_max;
        if (request < 8 * (int64_t)MIB) { s->file_done = 1; continue; }
        memset(&pc.action, 0, sizeof pc.action);
        pc.action.kind = MR_PC_ACTION_FILE;
        pc.action.scope_index = best;
        pc_copy(pc.action.scope_name, sizeof pc.action.scope_name, s->rel);
        pc_copy(pc.action.scope_label, sizeof pc.action.scope_label, s->label);
        pc.action.request_bytes = (uint64_t)request;
        pc.action.cold_file_bytes = (uint64_t)s->inactive_file;
        pc.action.anon_bytes = (uint64_t)(s->anon > 0 ? s->anon : 0);
        pc.action.water_mark_bytes = (uint64_t)(pc.target > 0 ? pc.target : 0);
        pc.action.batch_bytes = (uint64_t)request;
        pc.action.max_batches = 1;
        pc.action.psi_stop_centi = 1500;
        pc.have_action = 1;
        return 1;
    }

    /* Anonymous phase: only when the mode allows it and the ZRAM pool is
     * healthy enough to accept compressed pages. */
    if (!pc.allow_anon || pc.anon_blocked) return 0;
    if (m.psi_some_centi >= 1300) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "psi_high");
        return 0;
    }
    if (pc.swap_in_rate > 10000) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "swapping");
        return 0;
    }
    uint64_t room_anon = 0, room_logical = 0, room_physical = 0;
    int room_unlimited = 0;
    (void)mr_zram_pool_room(&m.zram, 256ull * MIB, 120,
                            &room_anon, &room_logical, &room_physical,
                            &room_unlimited);
    pc.res.zram_room_anon_bytes = (int64_t)room_anon;
    pc.res.zram_ratio_centi = m.zram.healthy_ratio_centi;
    pc.res.zram_healthy_devices = m.zram.healthy_count;
    pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
    if (m.zram.healthy_count == 0) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "zram_unhealthy");
        return 0;
    }
    if (room_anon < 16ull * MIB) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "zram_full");
        return 0;
    }
    for (;;) {
        int best = -1;
        int64_t best_score = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            struct pc_scope *s = &pc.scopes[i];
            if (s->protected_reason != 0 || s->anon_done || s->anon_batches >= 4)
                continue;
            if (pc.enrollment_required && !s->enrolled) continue;
            if (s->inactive_anon < min_anon) { s->anon_done = 1; continue; }
            if (s->active_anon > 0 && s->inactive_anon < s->active_anon / 8)
                continue;
            if (s->local_psi >= 1500) continue;
            int64_t score = s->inactive_anon;
            if (s->local_psi > 800) score /= 2;
            if (score > best_score) { best_score = score; best = i; }
        }
        if (best < 0) return 0;
        struct pc_scope *s = &pc.scopes[best];
        int64_t remaining_anon = pc.anon_budget - pc.anon_requested_total;
        int64_t remaining_max = pc.max_request - (int64_t)pc.res.requested_bytes;
        int64_t request = s->inactive_anon * 25 / 100;
        int64_t cap = 32 * (int64_t)MIB;
        if (pc.swap_in_rate > 3000 || m.zram.unhealthy_count > 0) cap = 16 * (int64_t)MIB;
        if (request > cap) request = cap;
        if (gap > 0 && request > gap) request = gap;
        if (request > remaining_anon) request = remaining_anon;
        if (request > remaining_max) request = remaining_max;
        if ((uint64_t)request > room_anon) request = (int64_t)room_anon;
        if (request < 8 * (int64_t)MIB) { s->anon_done = 1; continue; }
        memset(&pc.action, 0, sizeof pc.action);
        pc.action.kind = MR_PC_ACTION_ANON;
        pc.action.scope_index = best;
        pc_copy(pc.action.scope_name, sizeof pc.action.scope_name, s->rel);
        pc_copy(pc.action.scope_label, sizeof pc.action.scope_label, s->label);
        pc.action.request_bytes = (uint64_t)request;
        pc.action.cold_file_bytes = (uint64_t)(s->inactive_file > 0 ? s->inactive_file : 0);
        pc.action.anon_bytes = (uint64_t)s->inactive_anon;
        pc.action.water_mark_bytes = (uint64_t)(pc.target > 0 ? pc.target : 0);
        pc.action.batch_bytes = (uint64_t)request;
        pc.action.max_batches = 1;
        pc.action.psi_stop_centi = 1300;
        pc.have_action = 1;
        return 1;
    }
}

static const char *pc_map_exec_stop(int64_t stop)
{
    switch (stop) {
    case MR_BAL_EXEC_STOP_NONE: return "none";
    case MR_BAL_EXEC_STOP_NO_COLD_PAGES: return "no_cold_pages";
    case MR_BAL_EXEC_STOP_STALL: return "pressure_worse";
    case MR_BAL_EXEC_STOP_ERROR: return "error";
    case MR_BAL_EXEC_STOP_BUDGET_MET: return "none";
    case MR_BAL_EXEC_STOP_REFAULT: return "refault";
    case MR_BAL_EXEC_STOP_LOW_YIELD: return "no_gain";
    case MR_BAL_EXEC_STOP_UNSUPPORTED: return "refused";
    case MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE: return "pressure_worse";
    case MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE: return "telemetry_missing";
    case MR_BAL_EXEC_STOP_ZRAM_COST: return "zram_cost";
    case MR_BAL_EXEC_STOP_SWAP_IO: return "swap_io";
    case MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE: return "telemetry_missing";
    case MR_BAL_EXEC_STOP_EAGAIN_ASK_UNMET: return "eagain_ask_unmet";
    case MR_BAL_EXEC_STOP_EAGAIN_PARTIAL_RECLAIMED: return "eagain_partial_reclaimed";
    case MR_BAL_EXEC_STOP_EAGAIN_UNVERIFIABLE: return "eagain_unverifiable";
    default: return "error";
    }
}

static int pc_execute_action(const struct mr_pc_action *a)
{
    if (a == NULL || a->kind == MR_PC_ACTION_NONE) return 0;
    if (a->scope_index < 0 || a->scope_index >= pc.scope_count) return 0;
    const char *root = pc_scope_root();
    int fd = mr_bal_exec_open_scope_rel(root, a->scope_name);
    if (fd < 0) {
        pc_set_stop("scope_open_failed");
        return 0;
    }
    struct pc_scope_stats before, after;
    (void)pc_read_scope_stats(root, a->scope_name, &before);
    struct pc_machine m_before, m_after;
    if (pc_read_machine(&m_before) != 0) {
        (void)close(fd);
        pc_set_stop("telemetry_missing");
        return 0;
    }
    int64_t requested = 0, accepted = 0, observed_file = 0, observed_anon = 0;
    int64_t zram_orig_d = -1, zram_compr_d = -1, zram_used_d = -1;
    int64_t disk_delta = -1, swap_in_d = -1, swap_out_d = -1;
    int64_t refault_anon_d = -1, refault_file_d = -1;
    int64_t psi_before = m_before.psi_some_centi;
    int64_t psi_after = psi_before;
    int64_t psi_peak = psi_before;
    int64_t scope_anon_before = before.anon;
    int64_t scope_anon_after = before.anon;
    int64_t scope_file_before = before.file;
    int64_t scope_file_after = before.file;
    int64_t scope_swap_before = before.swap_current;
    int64_t scope_swap_after = before.swap_current;
    int64_t scope_psi_before = before.local_psi;
    int64_t scope_psi_after = before.local_psi;
    int64_t scope_psi_peak = before.local_psi;
    int action_ok = 0;
    if (a->kind == MR_PC_ACTION_FILE) {
        struct mr_bal_exec_config ec;
        memset(&ec, 0, sizeof ec);
        ec.budget_bytes = a->request_bytes;
        ec.batch_bytes = a->batch_bytes;
        ec.max_batches = 1;
        ec.psi_stop_centi = (uint32_t)a->psi_stop_centi;
        ec.expected_uid = (uint32_t)getuid();
        ec.settle_ms = 0;
        ec.refault_limit_bytes = 32ull * MIB;
        ec.min_yield_centi = 2000u;
        struct mr_bal_exec_result er;
        int rc = mr_bal_exec_run(fd, &ec, &er);
        if (rc == 0 && er.batches_attempted > 0) {
            action_ok = 1;
            requested = (int64_t)er.requested_bytes;
            accepted = (int64_t)(er.accepted_bytes + er.observed_on_reject_bytes);
            if (er.scope_file_before >= 0 && er.scope_file_after >= 0 &&
                er.scope_file_before > er.scope_file_after)
                observed_file = er.scope_file_before - er.scope_file_after;
            const char *estop = pc_map_exec_stop(er.stop_reason);
            pc_set_stop(estop);
            if (er.stop_reason == MR_BAL_EXEC_STOP_NO_COLD_PAGES ||
                er.stop_reason == MR_BAL_EXEC_STOP_LOW_YIELD ||
                er.stop_reason == MR_BAL_EXEC_STOP_EAGAIN_ASK_UNMET ||
                er.stop_reason == MR_BAL_EXEC_STOP_EAGAIN_PARTIAL_RECLAIMED ||
                er.stop_reason == MR_BAL_EXEC_STOP_EAGAIN_UNVERIFIABLE ||
                er.batches_accepted == 0)
                pc.scopes[a->scope_index].file_done = 1;
            if (er.stop_reason == MR_BAL_EXEC_STOP_REFAULT ||
                er.stop_reason == MR_BAL_EXEC_STOP_STALL ||
                er.stop_reason == MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE ||
                er.stop_reason == MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE ||
                er.stop_reason == MR_BAL_EXEC_STOP_ZRAM_COST ||
                er.stop_reason == MR_BAL_EXEC_STOP_SWAP_IO ||
                er.stop_reason == MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE ||
                er.stop_reason == MR_BAL_EXEC_STOP_ERROR ||
                er.stop_reason == MR_BAL_EXEC_STOP_UNKNOWN)
                pc.phase_done = 1;
        } else if (rc == 0) {
            if (er.status == MR_BAL_EXEC_NOT_DELEGATED)
                pc_set_stop("not_delegated");
            else if (er.status == MR_BAL_EXEC_WRONG_OWNER)
                pc_set_stop("wrong_owner");
            else if (er.status == MR_BAL_EXEC_REFUSED)
                pc_set_stop("refused");
            else
                pc_set_stop("error");
            pc.scopes[a->scope_index].file_done = 1;
        } else {
            pc_set_stop("error");
        }
    } else if (a->kind == MR_PC_ACTION_ANON) {
        struct mr_anon_config ac;
        mr_anon_config_default(&ac);
        ac.budget_bytes = a->request_bytes;
        ac.batch_bytes = a->batch_bytes;
        ac.max_batches = 1;
        ac.swappiness = 200;
        ac.psi_stop_centi = (uint32_t)a->psi_stop_centi;
        ac.psi_rise_stop_centi = 300;
        ac.min_compression_ratio_centi = 120;
        ac.zram_room_reserve_bytes = 256ull * MIB;
        ac.refault_limit_bytes = 32ull * MIB;
        ac.swap_io_limit_pages_per_s = 20000;
        ac.min_scope_anon_bytes = 16ull * MIB;
        ac.anon_fraction_percent = 25;
        ac.batch_pause_ms = 50;
        ac.disk_swap_activity_limit_pages_per_s = 2000;
        ac.preflight_window_ms = 200;
        ac.medium_risk_budget_percent = 50;
        ac.allow_idle_preflight = 1;
        ac.use_inactive_anon_cap = 1;
        struct mr_anon_result ar;
        int rc = mr_anon_reclaim_run(fd, &ac, &ar);
        if (rc == 0 && ar.batches_attempted > 0) {
            action_ok = 1;
            requested = (int64_t)ar.requested_bytes;
            accepted = (int64_t)ar.accepted_bytes;
            if (ar.scope_anon_drop_bytes > 0)
                observed_anon = ar.scope_anon_drop_bytes;
            if (ar.scope_file_drop_bytes > 0)
                observed_file = ar.scope_file_drop_bytes;
            if (ar.scope_anon_before >= 0) scope_anon_before = ar.scope_anon_before;
            if (ar.scope_anon_after >= 0) scope_anon_after = ar.scope_anon_after;
            if (ar.scope_file_before >= 0) scope_file_before = ar.scope_file_before;
            if (ar.scope_file_after >= 0) scope_file_after = ar.scope_file_after;
            if (ar.scope_swap_current_before >= 0) scope_swap_before = ar.scope_swap_current_before;
            if (ar.scope_swap_current_after >= 0) scope_swap_after = ar.scope_swap_current_after;
            if (ar.psi_before_centi >= 0) scope_psi_before = ar.psi_before_centi;
            if (ar.psi_after_centi >= 0) scope_psi_after = ar.psi_after_centi;
            if (ar.psi_peak_centi >= 0) scope_psi_peak = ar.psi_peak_centi;
            if (ar.batches_accepted == 0 || ar.stop == MR_ANON_STOP_NO_ANON)
                pc.scopes[a->scope_index].anon_done = 1;
            if (ar.stop == MR_ANON_STOP_ZRAM_UNHEALTHY ||
                ar.stop == MR_ANON_STOP_ZRAM_FULL ||
                ar.stop == MR_ANON_STOP_ZRAM_RATIO_LOW ||
                ar.stop == MR_ANON_STOP_DISK_SWAP_ACTIVE ||
                ar.stop == MR_ANON_STOP_BACKEND_UNKNOWN ||
                ar.stop == MR_ANON_STOP_PSI_HIGH ||
                ar.stop == MR_ANON_STOP_PSI_ROSE ||
                ar.stop == MR_ANON_STOP_SWAP_IO ||
                ar.stop == MR_ANON_STOP_REFAULT ||
                ar.stop == MR_ANON_STOP_ZRAM_COST ||
                ar.stop == MR_ANON_STOP_EAGAIN ||
                ar.stop == MR_ANON_STOP_MEASUREMENT_UNAVAILABLE ||
                ar.stop == MR_ANON_STOP_SWAP_MEASUREMENT ||
                ar.stop == MR_ANON_STOP_IDENTITY_CHANGED ||
                ar.stop == MR_ANON_STOP_WRITE_ERROR ||
                ar.stop == MR_ANON_STOP_SHORT_WRITE ||
                ar.stop == MR_ANON_STOP_BAD_SWAPPINESS ||
                ar.stop == MR_ANON_STOP_NO_SCOPE) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        mr_anon_stop_name(ar.stop));
                pc_set_stop(mr_anon_stop_name(ar.stop));
                if (ar.stop != MR_ANON_STOP_EAGAIN &&
                    ar.stop != MR_ANON_STOP_NO_SCOPE &&
                    ar.stop != MR_ANON_STOP_BAD_SWAPPINESS)
                    pc.phase_done = 1;
            } else if (ar.stop == MR_ANON_STOP_BUDGET_MET ||
                       ar.stop == MR_ANON_STOP_NONE) {
                pc_set_stop("none");
            } else if (ar.stop == MR_ANON_STOP_NO_ANON) {
                pc_set_stop("no_anon");
                pc.phase_done = 1;
            } else {
                pc_set_stop(mr_anon_stop_name(ar.stop));
            }
        } else if (rc == 0) {
            pc.anon_blocked = 1;
            pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                    mr_anon_stop_name(ar.stop));
            pc_set_stop(mr_anon_stop_name(ar.stop));
            pc.scopes[a->scope_index].anon_done = 1;
            if (ar.stop != MR_ANON_STOP_NO_ANON &&
                ar.stop != MR_ANON_STOP_EAGAIN)
                pc.phase_done = 1;
        } else {
            pc_set_stop("error");
            pc.phase_done = 1;
        }
    }
    (void)close(fd);
    if (!action_ok) return 0;
    (void)pc_read_scope_stats(root, a->scope_name, &after);
    if (pc_read_machine(&m_after) == 0) {
        psi_after = m_after.psi_some_centi;
        if (psi_after > psi_peak) psi_peak = psi_after;
        struct mr_zram_delta zd;
        mr_zram_pool_delta(&m_before.zram, &m_after.zram, &zd);
        zram_orig_d = zd.orig;
        zram_compr_d = zd.compr;
        zram_used_d = zd.used;
        disk_delta = m_after.disk_swap_used_bytes - m_before.disk_swap_used_bytes;
        if (m_after.pswpin >= m_before.pswpin)
            swap_in_d = m_after.pswpin - m_before.pswpin;
        if (m_after.pswpout >= m_before.pswpout)
            swap_out_d = m_after.pswpout - m_before.pswpout;
        if (m_after.refault_anon >= m_before.refault_anon)
            refault_anon_d = m_after.refault_anon - m_before.refault_anon;
        if (m_after.refault_file >= m_before.refault_file)
            refault_file_d = m_after.refault_file - m_before.refault_file;
        pc_update_peaks(&m_after);
        pc_update_swap_rate(&m_after);
        if (a->kind == MR_PC_ACTION_ANON) {
            if (zd.failed_increased || zd.unhealthy_grew) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "zram_unhealthy");
                pc_set_stop("zram_unhealthy");
                pc.phase_done = 1;
            }
            if (disk_delta > (int64_t)(64ull * MIB)) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "disk_swap_active");
                pc_set_stop("disk_swap_active");
                pc.phase_done = 1;
            }
            if (psi_after >= pc.psi_before + 300) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "psi_rose");
                pc_set_stop("psi_rose");
                pc.phase_done = 1;
            }
            if (refault_anon_d > (int64_t)(32ull * MIB)) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault");
                pc_set_stop("refault");
                pc.phase_done = 1;
            }
            if (swap_out_d > (requested / (int64_t)PAGE_BYTES) * 2 + 1000) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "swap_io");
                pc_set_stop("swap_io");
                pc.phase_done = 1;
            }
            if (observed_anon == 0 && accepted > 0) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "no_anon");
                pc_set_stop("no_anon");
                pc.phase_done = 1;
            }
        } else if (refault_file_d > (int64_t)(32ull * MIB)) {
            pc_set_stop("refault");
            pc.phase_done = 1;
        }
        if (psi_after >= 2500 || psi_after >= pc.psi_before + 800) {
            pc_set_stop("pressure_worse");
            pc.phase_done = 1;
        }
        if (pc.target > 0 && m_after.mem_available >= pc.target) {
            pc.res.target_met = 1;
            pc_set_stop("target_met");
            pc.phase_done = 1;
        }
    }
    struct pc_scope *s = &pc.scopes[a->scope_index];
    int was_used = s->used_file || s->used_anon;
    if (a->kind == MR_PC_ACTION_FILE) {
        s->file_batches++;
        if (!s->used_file) { s->used_file = 1; pc.res.file_scopes_used++; }
        pc.file_requested_total += requested;
    } else {
        s->anon_batches++;
        if (!s->used_anon) { s->used_anon = 1; pc.res.anon_scopes_used++; }
        pc.anon_requested_total += requested;
    }
    if (!was_used) pc.res.scopes_used++;
    if (after.readable) {
        s->current = after.current;
        s->anon = after.anon;
        s->file = after.file;
        s->active_file = after.active_file;
        s->inactive_file = after.inactive_file;
        s->active_anon = after.active_anon;
        s->inactive_anon = after.inactive_anon;
        s->refault_file = after.refault_file;
        s->refault_anon = after.refault_anon;
        s->swap_current = after.swap_current;
        s->local_psi = after.local_psi;
        if (a->kind == MR_PC_ACTION_FILE && s->inactive_file < 8 * (int64_t)MIB)
            s->file_done = 1;
        if (a->kind == MR_PC_ACTION_ANON && s->inactive_anon < 16 * (int64_t)MIB)
            s->anon_done = 1;
    }
    pc.res.requested_bytes += (uint64_t)requested;
    pc.res.accepted_bytes += (uint64_t)accepted;
    pc.res.observed_file_bytes += (uint64_t)observed_file;
    pc.res.observed_anon_bytes += (uint64_t)observed_anon;
    pc.res.batches++;
    if (psi_before > pc.res.psi_before_centi || pc.res.psi_before_centi == 0)
        pc.res.psi_before_centi = psi_before;
    if (psi_after > pc.res.psi_after_centi) pc.res.psi_after_centi = psi_after;
    if (psi_peak > pc.res.psi_peak_centi) pc.res.psi_peak_centi = psi_peak;
    if (swap_in_d > 0) pc.res.swap_in_pages += swap_in_d;
    if (swap_out_d > 0) pc.res.swap_out_pages += swap_out_d;
    if (refault_anon_d > 0) pc.res.refault_anon_pages += refault_anon_d;
    if (refault_file_d > 0) pc.res.refault_file_pages += refault_file_d;
    pc.last_action_kind = a->kind;
    pc.last_action_scope = a->scope_index;
    pc.last_action_requested = requested;
    pc.last_action_accepted = accepted;
    pc.last_action_observed_file = observed_file;
    pc.last_action_observed_anon = observed_anon;
    pc.last_action_zram_orig_delta = zram_orig_d;
    pc.last_action_zram_compr_delta = zram_compr_d;
    pc.last_action_zram_used_delta = zram_used_d;
    pc.last_action_disk_swap_delta = disk_delta;
    pc.last_action_swap_in = swap_in_d;
    pc.last_action_swap_out = swap_out_d;
    pc.last_action_refault_anon = refault_anon_d;
    pc.last_action_refault_file = refault_file_d;
    pc.last_action_psi_before = psi_before;
    pc.last_action_psi_after = psi_after;
    pc.last_action_psi_peak = psi_peak;
    pc.last_action_scope_anon_before = scope_anon_before;
    pc.last_action_scope_anon_after = scope_anon_after;
    pc.last_action_scope_file_before = scope_file_before;
    pc.last_action_scope_file_after = scope_file_after;
    pc.last_action_scope_swap_before = scope_swap_before;
    pc.last_action_scope_swap_after = scope_swap_after;
    pc.last_action_scope_psi_before = scope_psi_before;
    pc.last_action_scope_psi_after = scope_psi_after;
    pc.last_action_scope_psi_peak = scope_psi_peak;
    return 1;
}

static int pc_should_continue(void)
{
    if (pc.cancelled) {
        pc_set_stop("cancelled");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.phase_done) return 0;
    struct pc_machine m;
    if (pc_read_machine(&m) != 0) {
        pc_set_stop("telemetry_missing");
        pc.phase_done = 1;
        return 0;
    }
    pc_update_peaks(&m);
    if (pc.target > 0 && m.mem_available >= pc.target) {
        pc.res.target_met = 1;
        pc_set_stop("target_met");
        pc.phase_done = 1;
        return 0;
    }
    if (m.psi_some_centi >= 2500) {
        pc_set_stop("pressure_worse");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.res.batches >= pc.max_batches) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    if ((int64_t)pc.res.requested_bytes >= pc.max_request) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    return 1;
}

static void pc_settle(struct pc_machine *m)
{
    uint64_t settle_ms = pc.cfg.settle_ms;
    if (settle_ms == 0) return;
    int64_t start = pc_now_ms();
    int64_t end = start + (int64_t)settle_ms;
    int done30 = 0, done60 = 0, done300 = 0;
    int64_t last_avail = m->mem_available;
    for (;;) {
        int64_t now = pc_now_ms();
        int64_t elapsed = now - start;
        if (elapsed >= 30000 && !done30) {
            pc.res.mem_available_30s = last_avail;
            pc.res.settled_30s_delta = last_avail - pc.mem_available_before;
            done30 = 1;
        }
        if (elapsed >= 60000 && !done60) {
            pc.res.mem_available_60s = last_avail;
            pc.res.settled_60s_delta = last_avail - pc.mem_available_before;
            done60 = 1;
        }
        if (elapsed >= 300000 && !done300) {
            pc.res.mem_available_300s = last_avail;
            pc.res.settled_300s_delta = last_avail - pc.mem_available_before;
            done300 = 1;
        }
        if (now >= end) break;
        int64_t left = end - now;
        pc_sleep_ms(left < 250 ? left : 250);
        struct pc_machine sample;
        if (pc_read_machine(&sample) == 0) {
            last_avail = sample.mem_available;
            pc_update_peaks(&sample);
            if (sample.psi_some_centi > pc.psi_peak)
                pc.psi_peak = sample.psi_some_centi;
        }
    }
    pc.res.mem_available_settled = last_avail;
    pc.res.mem_available_settled_delta = last_avail - pc.mem_available_before;
    pc.res.settle_ms_observed = pc_now_ms() - start;
}

static int pc_finish(struct mr_pc_result *out)
{
    struct pc_machine m;
    if (pc_read_machine(&m) == 0) {
        pc_update_peaks(&m);
        pc.res.mem_available_after = m.mem_available;
        pc.res.mem_free_after = m.mem_free;
        pc.res.cached_after = m.cached;
        pc.res.anon_pages_after = m.anon_pages;
        pc.res.swap_free_after = m.swap_free;
        pc.res.zram_orig_after = m.zram.total_orig;
        pc.res.zram_compr_after = m.zram.total_compr;
        pc.res.zram_used_after = m.zram.total_used;
        pc.res.disk_swap_used_after = m.disk_swap_used_bytes;
        pc.res.psi_after_centi = m.psi_some_centi;
        if (m.psi_some_centi > pc.res.psi_peak_centi)
            pc.res.psi_peak_centi = m.psi_some_centi;
        pc.res.zram_room_anon_bytes = m.zram.healthy_room_anon;
        pc.res.zram_ratio_centi = m.zram.healthy_ratio_centi;
        pc.res.zram_healthy_devices = m.zram.healthy_count;
        pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
    }
    pc.res.mem_available_peak = pc.mem_available_peak;
    pc.res.psi_peak_centi = pc.psi_peak;
    pc.res.mem_available_delta = pc.res.mem_available_after - pc.mem_available_before;
    pc.res.mem_available_peak_delta = pc.mem_available_peak - pc.mem_available_before;
    pc.res.zram_orig_delta = pc.res.zram_orig_after - pc.res.zram_orig_before;
    pc.res.zram_compr_delta = pc.res.zram_compr_after - pc.res.zram_compr_before;
    pc.res.zram_used_delta = pc.res.zram_used_after - pc.res.zram_used_before;
    pc.res.disk_swap_used_delta = pc.res.disk_swap_used_after - pc.res.disk_swap_used_before;
    if (pc.res.observed_anon_bytes > 0 && pc.res.zram_used_delta >= 0)
        pc.res.anon_net_estimate_bytes = (int64_t)pc.res.observed_anon_bytes - pc.res.zram_used_delta;
    if (pc.res.zram_used_delta >= 0)
        pc.res.total_net_estimate_bytes = (int64_t)(pc.res.observed_file_bytes + pc.res.observed_anon_bytes) - pc.res.zram_used_delta;
    if (pc.cfg.settle_ms > 0 && !pc.cancelled)
        pc_settle(&m);
    pc.res.duration_ms = pc_now_ms() - pc.start_ms;
    if (pc.res.stop[0] == '\0') {
        if (pc.res.batches == 0) pc_set_stop("no_target");
        else pc_set_stop("none");
    }
    if (pc.cancelled) pc.res.status = MR_PC_STOPPED;
    else if (pc.res.batches == 0) pc.res.status = MR_PC_REFUSED;
    else if (strcmp(pc.res.stop, "error") == 0) pc.res.status = MR_PC_ERROR;
    else if (pc.res.target_met || strcmp(pc.res.stop, "none") == 0 ||
             strcmp(pc.res.stop, "budget_spent") == 0 ||
             strcmp(pc.res.stop, "no_target") == 0)
        pc.res.status = MR_PC_OK;
    else pc.res.status = MR_PC_PARTIAL;
    pc.finished = 1;
    if (out != NULL) *out = pc.res;
    return 0;
}

void mr_pc_config_default(struct mr_pc_config *cfg)
{
    if (cfg == NULL) return;
    memset(cfg, 0, sizeof *cfg);
    cfg->mode = MR_PC_SMART;
    cfg->target_bytes = 0;
    cfg->max_request_bytes = 0;
    cfg->max_batches = 0;
    cfg->settle_ms = 0;
    cfg->allow_anon = -1;
    cfg->include_self = 0;
}

int mr_pc_begin(const struct mr_pc_config *cfg)
{
    memset(&pc, 0, sizeof pc);
    mr_pc_config_default(&pc.cfg);
    if (cfg != NULL) pc.cfg = *cfg;
    if (pc.cfg.mode < MR_PC_QUICK || pc.cfg.mode > MR_PC_DEEP)
        pc.cfg.mode = MR_PC_SMART;
    pc.target = (int64_t)pc.cfg.target_bytes;
    pc.max_request = (int64_t)pc.cfg.max_request_bytes;
    pc.max_batches = pc.cfg.max_batches;
    pc.allow_anon = pc.cfg.allow_anon;
    if (pc.cfg.mode == MR_PC_QUICK) {
        if (pc.target == 0) pc.target = 0;
        if (pc.max_request == 0) pc.max_request = 512 * (int64_t)MIB;
        if (pc.max_batches == 0) pc.max_batches = 16;
        if (pc.allow_anon < 0) pc.allow_anon = 0;
        pc.file_budget = 512 * (int64_t)MIB;
        pc.anon_budget = 0;
    } else if (pc.cfg.mode == MR_PC_SMART) {
        if (pc.target == 0) pc.target = 9 * (int64_t)GIB;
        if (pc.max_request == 0) pc.max_request = 2 * (int64_t)GIB;
        if (pc.max_batches == 0) pc.max_batches = 64;
        if (pc.allow_anon < 0) pc.allow_anon = 1;
        pc.file_budget = 1 * (int64_t)GIB;
        pc.anon_budget = 1 * (int64_t)GIB;
    } else {
        if (pc.target == 0) pc.target = 8 * (int64_t)GIB;
        if (pc.max_request == 0) pc.max_request = 4 * (int64_t)GIB;
        if (pc.max_batches == 0) pc.max_batches = 128;
        if (pc.allow_anon < 0) pc.allow_anon = 1;
        pc.file_budget = 2 * (int64_t)GIB;
        pc.anon_budget = 2 * (int64_t)GIB;
    }
    pc.res.mode = pc.cfg.mode;
    pc.res.target_bytes = (uint64_t)(pc.target > 0 ? pc.target : 0);
    pc.res.mem_available_30s = -1;
    pc.res.mem_available_60s = -1;
    pc.res.mem_available_300s = -1;
    pc.res.settled_30s_delta = -1;
    pc.res.settled_60s_delta = -1;
    pc.res.settled_300s_delta = -1;
    pc.res.mem_available_settled = -1;
    pc.res.mem_available_settled_delta = -1;
    pc.res.anon_net_estimate_bytes = -1;
    pc.res.total_net_estimate_bytes = -1;
    pc.res.psi_before_centi = 0;
    pc.res.psi_after_centi = 0;
    pc.res.psi_peak_centi = 0;
    pc.start_ms = pc_now_ms();
    struct pc_machine m;
    if (pc_read_machine(&m) != 0) {
        pc_set_stop("telemetry_missing");
        pc.phase_done = 1;
        pc.active = 1;
        return -1;
    }
    pc.psi_before = m.psi_some_centi;
    pc.psi_peak = m.psi_some_centi;
    pc.mem_available_before = m.mem_available;
    pc.mem_available_peak = m.mem_available;
    pc.pswpin_last = m.pswpin;
    pc.pswpout_last = m.pswpout;
    pc.refault_anon_last = m.refault_anon;
    pc.refault_file_last = m.refault_file;
    pc.swap_sample_ms = pc_now_ms();
    pc.res.mem_total_before = m.mem_total;
    pc.res.mem_available_before = m.mem_available;
    pc.res.mem_free_before = m.mem_free;
    pc.res.cached_before = m.cached;
    pc.res.anon_pages_before = m.anon_pages;
    pc.res.swap_free_before = m.swap_free;
    pc.res.zram_orig_before = m.zram.total_orig;
    pc.res.zram_compr_before = m.zram.total_compr;
    pc.res.zram_used_before = m.zram.total_used;
    pc.res.disk_swap_used_before = m.disk_swap_used_bytes;
    pc.res.psi_before_centi = m.psi_some_centi;
    pc.res.psi_peak_centi = m.psi_some_centi;
    pc.res.zram_room_anon_bytes = m.zram.healthy_room_anon;
    pc.res.zram_ratio_centi = m.zram.healthy_ratio_centi;
    pc.res.zram_healthy_devices = m.zram.healthy_count;
    pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
    pc_scan_scopes();
    pc.active = 1;
    return 0;
}

void mr_pc_enroll_clear(void)
{
    pc.enrollment_required = 0;
    for (int i = 0; i < pc.scope_count; i++) pc.scopes[i].enrolled = 0;
}

int mr_pc_enroll_scope(const char *rel)
{
    if (rel == NULL || rel[0] == '\0') return 0;
    pc.enrollment_required = 1;
    for (int i = 0; i < pc.scope_count; i++) {
        if (strcmp(pc.scopes[i].rel, rel) == 0) {
            pc.scopes[i].enrolled = 1;
            return 1;
        }
    }
    return 0;
}

int mr_pc_begin_enrolled(const struct mr_pc_config *cfg,
                         const char *const *names, int count)
{
    if (mr_pc_begin(cfg) != 0) return -1;
    if (names != NULL && count > 0) {
        mr_pc_enroll_clear();
        for (int i = 0; i < count; i++)
            (void)mr_pc_enroll_scope(names[i]);
    }
    return 0;
}

int mr_pc_next_action(struct mr_pc_action *out)
{
    pc.have_action = 0;
    if (!pc.active || pc.finished) return 0;
    int rc = pc_choose_action();
    if (rc == 0 && (pc.stop[0] == '\0' || strcmp(pc.stop, "none") == 0))
        pc_set_stop("no_target");
    if (rc == 1 && out != NULL) *out = pc.action;
    return rc;
}

int mr_pc_execute_action(const struct mr_pc_action *action)
{
    if (!pc.active || pc.finished) return 0;
    return pc_execute_action(action);
}

int mr_pc_should_continue(void)
{
    if (!pc.active || pc.finished) return 0;
    return pc_should_continue();
}

int mr_pc_finish(struct mr_pc_result *out)
{
    if (!pc.active) return -1;
    if (pc.finished) {
        if (out != NULL) *out = pc.res;
        return 0;
    }
    return pc_finish(out);
}

void mr_pc_cancel(void) { pc.cancelled = 1; }
int mr_pc_busy(void) { return pc.active && !pc.finished; }
const struct mr_pc_result *mr_pc_last(void) { return &pc.res; }

const char *mr_pc_stop_name(const struct mr_pc_result *r)
{
    if (r == NULL || r->stop[0] == '\0') return "none";
    return r->stop;
}

int mr_pc_run_enrolled(const struct mr_pc_config *cfg,
                       const char *const *names, int count,
                       struct mr_pc_result *out)
{
    if (mr_pc_begin_enrolled(cfg, names, count) != 0) {
        if (out != NULL) *out = pc.res;
        return -1;
    }
    for (;;) {
        if (!mr_pc_should_continue()) break;
        struct mr_pc_action a;
        if (mr_pc_next_action(&a) != 1) break;
        if (!mr_pc_execute_action(&a)) break;
    }
    return mr_pc_finish(out);
}

int mr_pc_run(const struct mr_pc_config *cfg, struct mr_pc_result *out)
{
    if (mr_pc_begin(cfg) != 0) {
        if (out != NULL) *out = pc.res;
        return -1;
    }
    for (;;) {
        if (!mr_pc_should_continue()) break;
        struct mr_pc_action a;
        if (mr_pc_next_action(&a) != 1) break;
        if (!mr_pc_execute_action(&a)) break;
    }
    return mr_pc_finish(out);
}
