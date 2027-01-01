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
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <ctype.h>
#include <dirent.h>
#include <time.h>
#include <unistd.h>

#include "product_clean.h"
#include "balance_exec.h"
#include "anon_reclaim.h"
#include "reclaim_score.h"
#include "zram_stats.h"

#define MIB (1024ull * 1024ull)
#define GIB (1024ull * MIB)
#define PC_MAX_SCOPES 128
#define PC_HARD_MAX_REQUEST_BYTES (8ull * GIB)
#define PC_HARD_MAX_BATCHES 256u
#define PC_MAX_PROTECTED_APPS 32
#define PC_PATH_MAX 256
#define PC_LABEL_MAX 128
/* R19-B.1: bounded recent-refault observation window for candidate scoring.
 * Lifetime workingset_refault_file is never used as a risk ratio. */
#define PC_REFAULT_WINDOW_MS 250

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
    int64_t file_dirty;
    int64_t file_writeback;
    int64_t events_high;
    int64_t events_max;
    int64_t events_oom;
    int64_t events_oom_kill;
    int64_t swap_current;
    int64_t swapcached;
    int64_t local_psi;
    int64_t batch_cap;
    int64_t write_bytes_at_scan;
    int64_t scan_ms;
    int proc_count;
    int unknown_process;
    int file_batches;
    int anon_batches;
    int file_done;
    int anon_done;
    int used_file;
    int used_anon;
    int enrolled;
    int protected_reason;
    /* R19-A: scope observation endpoints captured at scan time. */
    int initial_readable;
    int64_t initial_file;
    int64_t initial_anon;
    int64_t initial_swap_current;
    int64_t initial_refault_file;
    int64_t initial_refault_anon;
    /* R19-B.1: scope identity and bounded refault window sample. */
    int identity_valid;
    uint64_t identity_dev;
    uint64_t identity_ino;
    int64_t refault_before_pages;
    int64_t refault_after_pages;
    int64_t refault_delta_pages;
    int64_t refault_anon_before_pages;
    int64_t refault_anon_after_pages;
    int64_t refault_anon_delta_pages;
    int64_t refault_before_ms;
    int64_t refault_window_ms;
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
    int64_t swap_cached;
    int64_t mem_used;
    int valid_mask;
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
    int64_t file_dirty;
    int64_t file_writeback;
    int64_t events_high;
    int64_t events_max;
    int64_t events_oom;
    int64_t events_oom_kill;
    int64_t swap_current;
    int64_t swapcached;
    int64_t local_psi;
    int identity_valid;
    uint64_t identity_dev;
    uint64_t identity_ino;
    int64_t sampled_ms;
};

struct pc_state {
    int active;
    int finished;
    int cancelled;
    struct mr_pc_config cfg;
    struct mr_pc_result_v2 res;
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
    int target_kind;
    int lock_fd;
    int inproc_busy;
    int64_t protected_foreground;
    int64_t protected_user;
    int64_t protected_desktop;
    int64_t protected_writing;
    int64_t protected_unknown;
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
    struct mr_zram_pool zram_before;
    int64_t host_swap_in_before;
    int64_t host_swap_out_before;
    int64_t host_refault_anon_before;
    int64_t host_refault_file_before;
    int host_counter_begin_valid;
    uint64_t batches_accepted;
    struct mr_pc_batch_record batch_records[MR_PC_MAX_BATCH_RECORDS];
    int batch_record_count;
    struct mr_pc_candidate_audit candidate_audit[MR_PC_MAX_CANDIDATE_AUDIT];
    int candidate_audit_count;
    int no_progress_streak;
    int64_t pending_candidate_score;
    char pending_candidate_reason[64];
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

static ssize_t pc_read_cmdline(long pid, char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/cmdline", pid);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ssize_t got = read(fd, buf, cap - 1);
    (void)close(fd);
    if (got < 0) return -1;
    buf[got] = '\0';
    return got;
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
    m->psi_some_centi = -1;
    m->pswpin = m->pswpout = -1;
    m->refault_anon = m->refault_file = -1;
    m->swap_cached = -1;
    m->mem_used = -1;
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
    m->swap_cached = pc_meminfo_kib(text, "SwapCached");
    if (m->mem_total <= 0 || m->mem_available < 0) return -1;
    m->mem_used = m->mem_total - m->mem_available;
    m->valid_mask |= MR_PC_TELEMETRY_MEMINFO;
    m->psi_some_centi = pc_parse_psi_some_centi("/proc/pressure/memory");
    if (m->psi_some_centi >= 0) m->valid_mask |= MR_PC_TELEMETRY_PSI;
    if (pc_read_text("/proc/vmstat", text, sizeof text) == 0) {
        m->pswpin = pc_vmstat_value(text, "pswpin");
        m->pswpout = pc_vmstat_value(text, "pswpout");
        m->refault_anon = pc_vmstat_value(text, "workingset_refault_anon");
        m->refault_file = pc_vmstat_value(text, "workingset_refault_file");
        if (m->pswpin >= 0 && m->pswpout >= 0)
            m->valid_mask |= MR_PC_TELEMETRY_VMSTAT;
    }
    (void)mr_zram_pool_read("/sys", "/proc/swaps", &m->zram);
    if (m->zram.any_readable) m->valid_mask |= MR_PC_TELEMETRY_ZRAM;
    if (m->zram.swaps_readable) m->valid_mask |= MR_PC_TELEMETRY_SWAPS;
    m->disk_swap_used_bytes = -1;
    m->zram_swap_used_bytes = -1;
    if (m->zram.swaps_readable) {
        m->disk_swap_used_bytes = m->zram.swap_disk_used_kb * 1024;
        m->zram_swap_used_bytes = m->zram.swap_zram_used_kb * 1024;
    }
    return 0;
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
    out->file_dirty = out->file_writeback = -1;
    out->events_high = out->events_max = out->events_oom = -1;
    out->events_oom_kill = -1;
    out->swapcached = -1;
    out->local_psi = -1;
    int fd = mr_bal_exec_open_scope_rel(root, rel);
    if (fd < 0) return -1;
    struct stat scope_st;
    if (fstat(fd, &scope_st) == 0) {
        out->identity_valid = 1;
        out->identity_dev = (uint64_t)scope_st.st_dev;
        out->identity_ino = (uint64_t)scope_st.st_ino;
    }
    int stat_fd = openat(fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (stat_fd >= 0) {
        char text[16384];
        ssize_t got = read(stat_fd, text, sizeof text - 1);
        (void)close(stat_fd);
        int stat_incomplete = (got == (ssize_t)(sizeof text - 1));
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
                    else if (strcmp(key, "file_dirty") == 0) out->file_dirty = v;
                    else if (strcmp(key, "file_writeback") == 0) out->file_writeback = v;
                    else if (strcmp(key, "swapcached") == 0) out->swapcached = v;
                }
                char *nl = strchr(line, '\n');
                line = nl ? nl + 1 : NULL;
            }
            /* A truncated memory.stat may have parsed a prefix of the
             * refault line; fail closed instead of trusting it. */
            if (stat_incomplete) out->refault_file = -1;
        }
    }
    out->sampled_ms = pc_now_ms();
    int ev_fd = openat(fd, "memory.events", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (ev_fd >= 0) {
        char text[1024];
        ssize_t got = read(ev_fd, text, sizeof text - 1);
        (void)close(ev_fd);
        if (got > 0) {
            text[got] = '\0';
            for (char *line = text; *line != '\0'; ) {
                char key[64];
                long long v = 0;
                if (sscanf(line, "%63s %lld", key, &v) == 2) {
                    if (strcmp(key, "high") == 0) out->events_high = v;
                    else if (strcmp(key, "max") == 0) out->events_max = v;
                    else if (strcmp(key, "oom") == 0) out->events_oom = v;
                    else if (strcmp(key, "oom_kill") == 0) out->events_oom_kill = v;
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

static int pc_stats_identity_same(const struct pc_scope_stats *a,
                                  const struct pc_scope_stats *b)
{
    return a != NULL && b != NULL && a->identity_valid && b->identity_valid &&
           a->identity_dev == b->identity_dev &&
           a->identity_ino == b->identity_ino;
}

static int pc_scope_identity_same(const struct pc_scope *s,
                                  const struct pc_scope_stats *st)
{
    return s != NULL && st != NULL && s->identity_valid && st->identity_valid &&
           s->identity_dev == st->identity_dev &&
           s->identity_ino == st->identity_ino;
}

static void pc_scope_apply_stats(struct pc_scope *s,
                                 const struct pc_scope_stats *st)
{
    if (s == NULL || st == NULL) return;
    s->current = st->current;
    s->anon = st->anon;
    s->file = st->file;
    s->active_file = st->active_file;
    s->inactive_file = st->inactive_file;
    s->active_anon = st->active_anon;
    s->inactive_anon = st->inactive_anon;
    s->refault_file = st->refault_file;
    s->refault_anon = st->refault_anon;
    s->file_dirty = st->file_dirty;
    s->file_writeback = st->file_writeback;
    s->events_high = st->events_high;
    s->events_max = st->events_max;
    s->events_oom = st->events_oom;
    s->events_oom_kill = st->events_oom_kill;
    s->swap_current = st->swap_current;
    s->swapcached = st->swapcached;
    s->local_psi = st->local_psi;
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

static int pc_lock_fd = -1;
static int pc_inproc_busy = 0;
static char pc_protected_apps[PC_MAX_PROTECTED_APPS][64];
static int pc_protected_app_count = 0;
static char pc_active_scope_cache[PC_PATH_MAX];
static int64_t pc_active_scope_ms = -1;

int64_t mr_pc_page_size(void)
{
    long v = sysconf(_SC_PAGESIZE);
    return v > 0 ? (int64_t)v : 4096;
}

static int pc_lock_acquire(void)
{
    if (__atomic_exchange_n(&pc_inproc_busy, 1, __ATOMIC_ACQ_REL) != 0)
        return -1;
    char path[512];
    const char *rt = getenv("XDG_RUNTIME_DIR");
    if (rt != NULL && rt[0] == '/') {
        snprintf(path, sizeof path, "%s/memreduct-product-clean.lock", rt);
    } else {
        snprintf(path, sizeof path, "/tmp/memreduct-product-clean-%lu.lock",
                 (unsigned long)getuid());
    }
    int fd = open(path, O_CREAT | O_RDWR | O_CLOEXEC, 0600);
    if (fd < 0) {
        __atomic_store_n(&pc_inproc_busy, 0, __ATOMIC_RELEASE);
        return -1;
    }
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        (void)close(fd);
        __atomic_store_n(&pc_inproc_busy, 0, __ATOMIC_RELEASE);
        return -1;
    }
    pc_lock_fd = fd;
    return 0;
}

static void pc_lock_release(void)
{
    if (pc_lock_fd >= 0) {
        (void)flock(pc_lock_fd, LOCK_UN);
        (void)close(pc_lock_fd);
        pc_lock_fd = -1;
    }
    __atomic_store_n(&pc_inproc_busy, 0, __ATOMIC_RELEASE);
}

static void pc_lower_copy(char *dst, size_t cap, const char *src)
{
    if (dst == NULL || cap == 0) return;
    size_t i = 0;
    if (src != NULL) {
        for (; src[i] != '\0' && i + 1 < cap; i++)
            dst[i] = (char)tolower((unsigned char)src[i]);
    }
    dst[i] = '\0';
}

static int pc_contains_ci(const char *haystack, const char *needle)
{
    if (haystack == NULL || needle == NULL || needle[0] == '\0') return 0;
    size_t n = strlen(needle);
    for (const char *p = haystack; *p != '\0'; p++) {
        size_t i = 0;
        while (i < n && p[i] != '\0' &&
               tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i]))
            i++;
        if (i == n) return 1;
    }
    return 0;
}

static void pc_add_protected_app(const char *name)
{
    if (name == NULL || name[0] == '\0' || pc_protected_app_count >= PC_MAX_PROTECTED_APPS)
        return;
    char tmp[64];
    size_t n = 0;
    while (*name == ' ' || *name == '\t') name++;
    while (name[n] != '\0' && name[n] != ',' && name[n] != '\n' &&
           name[n] != '\r' && name[n] != '#' && n + 1 < sizeof tmp) {
        tmp[n] = name[n];
        n++;
    }
    while (n > 0 && (tmp[n - 1] == ' ' || tmp[n - 1] == '\t')) n--;
    tmp[n] = '\0';
    if (n == 0) return;
    for (int i = 0; i < pc_protected_app_count; i++)
        if (strcmp(pc_protected_apps[i], tmp) == 0) return;
    pc_lower_copy(pc_protected_apps[pc_protected_app_count], 64, tmp);
    pc_protected_app_count++;
}

static void pc_load_protected_apps(void)
{
    pc_protected_app_count = 0;
    const char *env = getenv("MEMREDUCT_PROTECT_APPS");
    if (env != NULL && env[0] != '\0') {
        char buf[1024];
        pc_copy(buf, sizeof buf, env);
        char *save = NULL;
        for (char *tok = strtok_r(buf, ",", &save); tok != NULL;
             tok = strtok_r(NULL, ",", &save))
            pc_add_protected_app(tok);
    }
    char path[512];
    const char *xdg = getenv("XDG_CONFIG_HOME");
    if (xdg != NULL && xdg[0] == '/') {
        snprintf(path, sizeof path, "%s/memreduct-zamak/protected-apps.conf", xdg);
    } else {
        const char *home = getenv("HOME");
        if (home == NULL || home[0] != '/') return;
        snprintf(path, sizeof path, "%s/.config/memreduct-zamak/protected-apps.conf", home);
    }
    FILE *f = fopen(path, "re");
    if (f == NULL) return;
    char line[256];
    while (fgets(line, sizeof line, f) != NULL) {
        char *hash = strchr(line, '#');
        if (hash != NULL) *hash = '\0';
        char *save = NULL;
        for (char *tok = strtok_r(line, ",", &save); tok != NULL;
             tok = strtok_r(NULL, ",", &save))
            pc_add_protected_app(tok);
    }
    (void)fclose(f);
}

static int pc_scope_rel_from_cgroup(const char *text, char *out, size_t cap)
{
    if (text == NULL || out == NULL || cap == 0) return -1;
    const char *line = strstr(text, "0::");
    if (line == NULL) return -1;
    line += 3;
    const char *nl = strchr(line, '\n');
    size_t n = nl != NULL ? (size_t)(nl - line) : strlen(line);
    char path[512];
    if (n >= sizeof path) n = sizeof path - 1;
    memcpy(path, line, n);
    path[n] = '\0';
    const char *marker = strstr(path, "/app.slice/");
    if (marker != NULL) marker += strlen("/app.slice/");
    else if (path[0] == '/') marker = path + 1;
    else marker = path;
    if (marker[0] == '\0') return -1;
    pc_copy(out, cap, marker);
    return 0;
}

static int pc_read_hyprland_active_scope(char *out, size_t cap)
{
    if (out == NULL || cap == 0) return -1;
    out[0] = '\0';
    FILE *f = popen("timeout 0.25 hyprctl activewindow -j 2>/dev/null", "r");
    if (f == NULL) return -1;
    char text[8192];
    size_t got = fread(text, 1, sizeof text - 1, f);
    int failed = ferror(f);
    (void)pclose(f);
    if (failed || got == 0) return -1;
    text[got] = '\0';
    const char *p = strstr(text, "\"pid\"");
    if (p == NULL) return -1;
    p = strchr(p, ':');
    if (p == NULL) return -1;
    p++;
    while (*p == ' ' || *p == '\t') p++;
    long pid = strtol(p, NULL, 10);
    if (pid <= 0) return -1;
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/cgroup", pid);
    char cg[1024];
    if (pc_read_text(path, cg, sizeof cg) != 0) return -1;
    return pc_scope_rel_from_cgroup(cg, out, cap);
}

static const char *pc_active_scope(void)
{
    int64_t now = pc_now_ms();
    if (pc_active_scope_ms >= 0 && now - pc_active_scope_ms < 1000)
        return pc_active_scope_cache;
    pc_active_scope_cache[0] = '\0';
    (void)pc_read_hyprland_active_scope(pc_active_scope_cache,
                                        sizeof pc_active_scope_cache);
    pc_active_scope_ms = now;
    return pc_active_scope_cache;
}

static int pc_name_is_desktop_or_media(const char *name)
{
    static const char *const names[] = {
        "hyprland", "waybar", "swaync", "mako", "dunst", "pipewire",
        "wireplumber", "pulseaudio", "pipewire-pulse", "xdg-desktop-portal",
        "gnome-shell", "plasmashell", "kwin", "xwayland", "dbus-daemon",
        "systemd", "capy", "dsh", "mrl", "memreduct", "sway", "i3",
        "xfce4-panel", "lxqt-panel", "polkit", "gvfs", "tracker",
        "kded", "ksmserver", "gnome-session", "mpv", "vlc", "ffplay",
        "obs", "gstreamer", "spotify", "rhythmbox", "totem", "celluloid",
        "audacious", "cmus", "pavucontrol", "alsamixer", NULL
    };
    for (int i = 0; names[i] != NULL; i++)
        if (pc_contains_ci(name, names[i])) return 1;
    return 0;
}

static int pc_name_is_protected_user(const char *name)
{
    for (int i = 0; i < pc_protected_app_count; i++)
        if (pc_contains_ci(name, pc_protected_apps[i])) return 1;
    return 0;
}

static int64_t pc_read_pid_write_bytes(long pid)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/io", pid);
    char text[1024];
    if (pc_read_text(path, text, sizeof text) != 0) return -1;
    const char *p = strstr(text, "write_bytes:");
    if (p == NULL) return -1;
    p += strlen("write_bytes:");
    while (*p == ' ' || *p == '\t') p++;
    return strtoll(p, NULL, 10);
}

static int pc_read_pid_state(long pid, char *state)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/stat", pid);
    char text[1024];
    if (pc_read_text(path, text, sizeof text) != 0) return -1;
    const char *rp = strrchr(text, ')');
    if (rp == NULL || rp[1] != ' ') return -1;
    *state = rp[2];
    return 0;
}

static void pc_scan_scope_processes(struct pc_scope *s, const char *active_scope)
{
    s->proc_count = 0;
    s->unknown_process = 0;
    s->write_bytes_at_scan = 0;
    s->scan_ms = pc_now_ms();
    DIR *dir = opendir("/proc");
    if (dir == NULL) {
        s->unknown_process = 1;
        return;
    }
    struct dirent *e;
    while ((e = readdir(dir)) != NULL) {
        if (e->d_name[0] < '0' || e->d_name[0] > '9') continue;
        long pid = strtol(e->d_name, NULL, 10);
        if (pid <= 0) continue;
        char path[64];
        snprintf(path, sizeof path, "/proc/%ld/cgroup", pid);
        char cg[1024];
        if (pc_read_text(path, cg, sizeof cg) != 0) continue;
        char rel[PC_PATH_MAX];
        if (pc_scope_rel_from_cgroup(cg, rel, sizeof rel) != 0) continue;
        if (strcmp(rel, s->rel) != 0) continue;
        s->proc_count++;
        if (pid == (long)getpid() || pid == (long)getppid()) {
            if (s->protected_reason == 0) s->protected_reason = 1;
        }
        if (active_scope != NULL && active_scope[0] != '\0' &&
            strcmp(active_scope, s->rel) == 0) {
            if (s->protected_reason == 0) s->protected_reason = 7;
        }
        snprintf(path, sizeof path, "/proc/%ld/comm", pid);
        char comm[128];
        if (pc_read_text(path, comm, sizeof comm) != 0) {
            s->unknown_process = 1;
        } else {
            char *nl = strchr(comm, '\n');
            if (nl != NULL) *nl = '\0';
            if (pc_name_is_protected_user(comm)) {
                if (s->protected_reason == 0) s->protected_reason = 2;
            } else if (pc_name_is_desktop_or_media(comm)) {
                if (s->protected_reason == 0) s->protected_reason = 3;
            }
        }
        char cmd[512];
        ssize_t cmd_len = pc_read_cmdline(pid, cmd, sizeof cmd);
        if (cmd_len > 0) {
            for (ssize_t i = 0; i < cmd_len; i++)
                if (cmd[i] == '\0') cmd[i] = ' ';
            cmd[cmd_len] = '\0';
            if (pc_name_is_protected_user(cmd)) {
                if (s->protected_reason == 0) s->protected_reason = 2;
            } else if (pc_name_is_desktop_or_media(cmd)) {
                if (s->protected_reason == 0) s->protected_reason = 3;
            }
        }
        char state = '?';
        if (pc_read_pid_state(pid, &state) == 0 && state == 'D') {
            if (s->protected_reason == 0) s->protected_reason = 6;
        }
        int64_t wb = pc_read_pid_write_bytes(pid);
        if (wb > 0) s->write_bytes_at_scan += wb;
    }
    (void)closedir(dir);
}

static int pc_scope_write_bytes_now(const char *rel, int *dstate, int *unknown)
{
    *dstate = 0;
    *unknown = 0;
    int64_t total = 0;
    DIR *dir = opendir("/proc");
    if (dir == NULL) { *unknown = 1; return -1; }
    struct dirent *e;
    while ((e = readdir(dir)) != NULL) {
        if (e->d_name[0] < '0' || e->d_name[0] > '9') continue;
        long pid = strtol(e->d_name, NULL, 10);
        if (pid <= 0) continue;
        char path[64];
        snprintf(path, sizeof path, "/proc/%ld/cgroup", pid);
        char cg[1024];
        if (pc_read_text(path, cg, sizeof cg) != 0) continue;
        char r[PC_PATH_MAX];
        if (pc_scope_rel_from_cgroup(cg, r, sizeof r) != 0) continue;
        if (strcmp(r, rel) != 0) continue;
        char state = '?';
        if (pc_read_pid_state(pid, &state) == 0 && state == 'D') *dstate = 1;
        int64_t wb = pc_read_pid_write_bytes(pid);
        if (wb < 0) *unknown = 1;
        else total += wb;
    }
    (void)closedir(dir);
    return total;
}

static void pc_protect_scope(struct pc_scope *s, int reason)
{
    if (s->protected_reason != 0) return;
    s->protected_reason = reason;
    pc.res.protected_scopes_skipped++;
    if (reason == 7) { pc.protected_foreground++; pc.res.protected_foreground_scopes++; }
    else if (reason == 2) { pc.protected_user++; pc.res.protected_user_scopes++; }
    else if (reason == 3) { pc.protected_desktop++; pc.res.protected_desktop_scopes++; }
    else if (reason == 6) { pc.protected_writing++; pc.res.protected_writing_scopes++; }
    else if (reason == 8) { pc.protected_unknown++; pc.res.protected_unknown_scopes++; }
}

static void pc_scope_protection_refresh(struct pc_scope *s)
{
    if (s->protected_reason != 0) return;
    const char *active = pc_active_scope();
    if (active != NULL && active[0] != '\0' && strcmp(active, s->rel) == 0) {
        pc_protect_scope(s, 7);
        return;
    }
    int dstate = 0, unknown = 0;
    int64_t now_bytes = pc_scope_write_bytes_now(s->rel, &dstate, &unknown);
    if (dstate) { pc_protect_scope(s, 6); return; }
    if (now_bytes >= 0 && s->write_bytes_at_scan >= 0 &&
        now_bytes - s->write_bytes_at_scan > (int64_t)(1ull * MIB)) {
        pc_protect_scope(s, 6);
        return;
    }
    if ((unknown || s->unknown_process) && s->current > (int64_t)(64ull * MIB)) {
        pc_protect_scope(s, 8);
        return;
    }
}

static void pc_count_protection(struct pc_scope *s)
{
    if (s->protected_reason == 0) return;
    pc.res.protected_scopes_skipped++;
    if (s->protected_reason == 7) { pc.protected_foreground++; pc.res.protected_foreground_scopes++; }
    else if (s->protected_reason == 2) { pc.protected_user++; pc.res.protected_user_scopes++; }
    else if (s->protected_reason == 3) { pc.protected_desktop++; pc.res.protected_desktop_scopes++; }
    else if (s->protected_reason == 6) { pc.protected_writing++; pc.res.protected_writing_scopes++; }
    else if (s->protected_reason == 8) { pc.protected_unknown++; pc.res.protected_unknown_scopes++; }
}

static void pc_scan_scopes(void)
{
    pc.scope_count = 0;
    pc_load_protected_apps();
    const char *active_scope = pc_active_scope();
    const char *root = pc_scope_root();
    static char names[PC_MAX_SCOPES * PC_PATH_MAX];
    int64_t count = mr_bal_exec_list_scopes_tree(root, (uint32_t)getuid(),
                                                 names, (uint32_t)sizeof names);
    char self_rel[PC_PATH_MAX];
    self_rel[0] = '\0';
    (void)pc_self_rel(self_rel, sizeof self_rel);
    int64_t max_before_ms = 0;
    for (int64_t i = 0; i < count && pc.scope_count < PC_MAX_SCOPES; i++) {
        const char *rel = mr_bal_exec_tree_scope_name(i);
        if (rel == NULL || rel[0] == '\0') continue;
        struct pc_scope *s = &pc.scopes[pc.scope_count];
        memset(s, 0, sizeof *s);
        s->current = s->anon = s->file = s->active_file = -1;
        s->inactive_file = s->active_anon = s->inactive_anon = -1;
        s->refault_file = s->refault_anon = s->swap_current = -1;
        s->initial_file = s->initial_anon = s->initial_swap_current = -1;
        s->initial_refault_file = s->initial_refault_anon = -1;
        s->file_dirty = s->file_writeback = -1;
        s->events_high = s->events_max = s->events_oom = -1;
        s->events_oom_kill = -1;
        s->refault_before_pages = -1;
        s->refault_after_pages = -1;
        s->refault_delta_pages = -1;
        s->refault_anon_before_pages = -1;
        s->refault_anon_after_pages = -1;
        s->refault_anon_delta_pages = -1;
        s->refault_before_ms = -1;
        s->refault_window_ms = -1;
        s->batch_cap = 32 * (int64_t)MIB;
        pc_copy(s->rel, sizeof s->rel, rel);
        const char *base = strrchr(rel, '/');
        base = base ? base + 1 : rel;
        pc_copy(s->label, sizeof s->label, base);
        struct pc_scope_stats st;
        if (pc_read_scope_stats(root, rel, &st) != 0) {
            s->protected_reason = 5;
            pc.res.protected_scopes_skipped++;
        } else {
            pc_scope_apply_stats(s, &st);
            s->initial_readable = 1;
            s->initial_file = st.file;
            s->initial_anon = st.anon;
            s->initial_swap_current = st.swap_current;
            s->initial_refault_file = st.refault_file;
            s->initial_refault_anon = st.refault_anon;
            s->identity_valid = st.identity_valid;
            s->identity_dev = st.identity_dev;
            s->identity_ino = st.identity_ino;
            s->refault_before_pages = st.refault_file;
            s->refault_anon_before_pages = st.refault_anon;
            s->refault_before_ms = st.sampled_ms;
            if (s->refault_before_ms > max_before_ms)
                max_before_ms = s->refault_before_ms;
        }
        pc.scope_count++;
    }
    int64_t target_end_ms = (max_before_ms > 0 ? max_before_ms : pc_now_ms())
                            + PC_REFAULT_WINDOW_MS;
    int64_t now_ms = pc_now_ms();
    if (now_ms < target_end_ms) pc_sleep_ms(target_end_ms - now_ms);
    for (int i = 0; i < pc.scope_count; i++) {
        struct pc_scope *s = &pc.scopes[i];
        if (s->protected_reason == 5 || !s->initial_readable) continue;
        struct pc_scope_stats after;
        int read_rc = pc_read_scope_stats(root, s->rel, &after);
        int64_t after_ms = after.sampled_ms > 0 ? after.sampled_ms
                                                : pc_now_ms();
        if (s->refault_before_ms >= 0 && after_ms > s->refault_before_ms)
            s->refault_window_ms = after_ms - s->refault_before_ms;
        if (read_rc != 0 || !pc_scope_identity_same(s, &after)) {
            s->refault_after_pages = -1;
            s->refault_delta_pages = -1;
            s->refault_anon_after_pages = -1;
            s->refault_anon_delta_pages = -1;
            continue;
        }
        s->refault_after_pages = after.refault_file;
        s->refault_anon_after_pages = after.refault_anon;
        int64_t delta = -1;
        if (s->refault_before_pages >= 0 && after.refault_file >= 0 &&
            s->refault_window_ms > 0 &&
            mr_ra_counter_delta(s->refault_before_pages, after.refault_file,
                                &delta)) {
            s->refault_delta_pages = delta;
        } else {
            s->refault_delta_pages = -1;
        }
        int64_t anon_delta = -1;
        if (s->refault_anon_before_pages >= 0 && after.refault_anon >= 0 &&
            s->refault_window_ms > 0 &&
            mr_ra_counter_delta(s->refault_anon_before_pages,
                                after.refault_anon, &anon_delta)) {
            s->refault_anon_delta_pages = anon_delta;
        } else {
            s->refault_anon_delta_pages = -1;
        }
        pc_scope_apply_stats(s, &after);
    }
    for (int i = 0; i < pc.scope_count; i++) {
        struct pc_scope *s = &pc.scopes[i];
        if (s->protected_reason == 5) continue;
        if (!s->initial_readable) {
            s->protected_reason = 5;
            pc.res.protected_scopes_skipped++;
            continue;
        }
        if (self_rel[0] != '\0' && strcmp(s->rel, self_rel) == 0) {
            s->protected_reason = 1;
            pc.res.self_cgroup_skipped++;
            pc.res.protected_scopes_skipped++;
        } else if (s->current < (int64_t)(16ull * MIB)) {
            s->protected_reason = 4;
            pc.res.protected_scopes_skipped++;
        } else {
            pc_scan_scope_processes(s, active_scope);
            if (s->protected_reason == 0 &&
                (strstr(s->rel, "dsh-") != NULL ||
                 strstr(s->rel, "mrl-") != NULL ||
                 strstr(s->rel, "app-r9-") != NULL))
                s->protected_reason = 2;
            pc_count_protection(s);
        }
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
    if (m->mem_available >= 0 && m->mem_available > pc.mem_available_peak)
        pc.mem_available_peak = m->mem_available;
    if (m->psi_some_centi >= 0 && m->psi_some_centi > pc.psi_peak)
        pc.psi_peak = m->psi_some_centi;
}

static void pc_update_swap_rate(const struct pc_machine *m)
{
    if (m->pswpin < 0 || m->pswpout < 0) return;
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
    if (pc.target_kind == MR_PC_TARGET_NONE || pc.target <= 0) return 0;
    if (pc.target_kind == MR_PC_TARGET_USED) {
        if (m->mem_used < 0) return 0;
        return m->mem_used > pc.target ? m->mem_used - pc.target : 0;
    }
    if (m->mem_available >= pc.target) return 0;
    return pc.target - m->mem_available;
}

static int pc_target_met_now(const struct pc_machine *m)
{
    return pc.target_kind != MR_PC_TARGET_NONE && pc.target > 0 &&
           pc_target_gap(m) == 0;
}

static struct mr_pc_candidate_audit pc_build_scope_audit(
    const struct pc_scope *s, const char *phase, int64_t page_size)
{
    struct mr_pc_candidate_audit audit;
    memset(&audit, 0, sizeof audit);
    pc_copy(audit.scope_name, sizeof audit.scope_name, s->rel);
    pc_copy(audit.scope_label, sizeof audit.scope_label, s->label);
    pc_copy(audit.phase, sizeof audit.phase, phase);
    audit.inactive_file = s->inactive_file;
    audit.active_file = s->active_file;
    audit.file_bytes = s->file;
    audit.file_dirty = s->file_dirty;
    audit.file_writeback = s->file_writeback;
    audit.events_high = s->events_high;
    audit.events_max = s->events_max;
    audit.events_oom = s->events_oom;
    audit.events_oom_kill = s->events_oom_kill;
    audit.refault_file_pages = s->refault_file;
    audit.local_psi = s->local_psi;
    audit.refault_before_pages = s->refault_before_pages;
    audit.refault_after_pages = s->refault_after_pages;
    audit.refault_delta_pages = s->refault_delta_pages;
    audit.refault_window_ms = s->refault_window_ms;
    audit.refault_rate_bytes_per_s = -1;
    audit.refault_ratio_centi = -1;
    if (s->refault_delta_pages >= 0 && s->refault_window_ms > 0 &&
        page_size > 0) {
        audit.refault_rate_bytes_per_s = mr_rs_refault_rate_bytes(
            s->refault_delta_pages, page_size, s->refault_window_ms);
        audit.refault_ratio_centi = s->file > 0
            ? mr_rs_ratio_centi(audit.refault_rate_bytes_per_s, s->file)
            : 0;
    }
    audit.inactive_anon = s->inactive_anon;
    audit.active_anon = s->active_anon;
    audit.anon_bytes = s->anon;
    audit.refault_anon_pages = s->refault_anon;
    audit.refault_anon_before_pages = s->refault_anon_before_pages;
    audit.refault_anon_after_pages = s->refault_anon_after_pages;
    audit.refault_anon_delta_pages = s->refault_anon_delta_pages;
    audit.refault_anon_window_ms = s->refault_window_ms;
    audit.refault_anon_rate_bytes_per_s = -1;
    audit.refault_anon_ratio_centi = -1;
    if (s->refault_anon_delta_pages >= 0 && s->refault_window_ms > 0 &&
        page_size > 0) {
        audit.refault_anon_rate_bytes_per_s = mr_rs_refault_rate_bytes(
            s->refault_anon_delta_pages, page_size, s->refault_window_ms);
        audit.refault_anon_ratio_centi = s->anon > 0
            ? mr_rs_ratio_centi(audit.refault_anon_rate_bytes_per_s, s->anon)
            : 0;
    }
    audit.score = -1;
    return audit;
}

static int pc_choose_action(void)
{
    struct pc_machine m;
    if (pc_read_machine(&m) != 0) {
        pc_set_stop("telemetry_missing");
        pc.phase_done = 1;
        return 0;
    }
    pc.res.telemetry_valid = m.valid_mask;
    pc_update_peaks(&m);
    pc_update_swap_rate(&m);
    if (pc_target_met_now(&m)) {
        pc.res.target_met = 1;
        pc_set_stop("target_met");
        pc.phase_done = 1;
        return 0;
    }
    if ((m.valid_mask & MR_PC_TELEMETRY_PSI) && m.psi_some_centi >= 2500) {
        pc_set_stop("pressure_baseline");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.res.batches >= pc.max_batches) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.max_request <= 0 || (int64_t)pc.res.requested_bytes >= pc.max_request) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    int64_t gap = pc_target_gap(&m);
    int64_t min_file = pc.cfg.mode == MR_PC_DEEP ? 4 * (int64_t)MIB : 8 * (int64_t)MIB;
    int64_t min_anon = pc.cfg.mode == MR_PC_DEEP ? 8 * (int64_t)MIB : 16 * (int64_t)MIB;

    /* File phase: rank scopes by cold inactive_file discounted by active,
     * dirty/writeback, refault and local-PSI risk.  Unknown metrics fail
     * closed; the chosen scope and every skip reason stay auditable. */
    struct mr_rs_config rcfg;
    mr_rs_config_default(&rcfg);
    rcfg.min_cold_bytes = min_file;
    int64_t page_size = mr_pc_page_size();
    pc.candidate_audit_count = 0;
    for (;;) {
        int best = -1;
        int64_t best_score = 0;
        pc.candidate_audit_count = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            struct pc_scope *s = &pc.scopes[i];
            struct mr_pc_candidate_audit audit =
                pc_build_scope_audit(s, "file", page_size);
            if (s->protected_reason != 0) {
                pc_copy(audit.reason, sizeof audit.reason, "protected");
            } else if (pc.enrollment_required && !s->enrolled) {
                pc_copy(audit.reason, sizeof audit.reason, "not_enrolled");
            } else if (s->file_done || s->file_batches >= 4) {
                pc_copy(audit.reason, sizeof audit.reason, "done");
            } else {
                pc_scope_protection_refresh(s);
                if (s->protected_reason != 0) {
                    pc_copy(audit.reason, sizeof audit.reason, "protected");
                } else {
                    struct mr_rs_scope_input in;
                    memset(&in, 0, sizeof in);
                    in.inactive_file = s->inactive_file;
                    in.active_file = s->active_file;
                    in.file_bytes = s->file;
                    in.file_dirty = s->file_dirty;
                    in.file_writeback = s->file_writeback;
                    in.refault_delta_pages = s->refault_delta_pages;
                    in.refault_window_ms = s->refault_window_ms;
                    in.page_size = page_size;
                    in.local_psi = s->local_psi;
                    struct mr_rs_scope_score sc;
                    mr_rs_scope_score(&rcfg, &in, &sc);
                    audit.eligible = sc.eligible;
                    audit.score = sc.score;
                    pc_copy(audit.reason, sizeof audit.reason,
                            mr_rs_reason_name(sc.reason));
                    if (sc.reason == MR_RS_NO_COLD_PAGES)
                        s->file_done = 1;
                    if (sc.eligible && sc.score > best_score) {
                        best = i;
                        best_score = sc.score;
                        pc_copy(pc.pending_candidate_reason,
                                sizeof pc.pending_candidate_reason,
                                mr_rs_reason_name(sc.reason));
                        pc.pending_candidate_score = sc.score;
                    }
                }
            }
            if (pc.candidate_audit_count < MR_PC_MAX_CANDIDATE_AUDIT)
                pc.candidate_audit[pc.candidate_audit_count++] = audit;
        }
        if (best < 0) break;
        struct pc_scope *s = &pc.scopes[best];
        int64_t remaining_file = pc.file_budget - pc.file_requested_total;
        int64_t remaining_max = pc.max_request - (int64_t)pc.res.requested_bytes;
        int64_t request = s->inactive_file * 25 / 100;
        int64_t cap = s->batch_cap;
        if (cap < 8 * (int64_t)MIB) cap = 8 * (int64_t)MIB;
        if (cap > 32 * (int64_t)MIB) cap = 32 * (int64_t)MIB;
        if ((m.valid_mask & MR_PC_TELEMETRY_PSI) && m.psi_some_centi >= 800 &&
            cap > 16 * (int64_t)MIB)
            cap = 16 * (int64_t)MIB;
        if (request > cap) request = cap;
        if (pc.target_kind != MR_PC_TARGET_NONE && gap > 0 && request > gap)
            request = gap;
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

    /* Anonymous phase: fail closed when any required telemetry is missing. */
    if (!pc.allow_anon || pc.anon_blocked) return 0;
    int anon_need = MR_PC_TELEMETRY_PSI | MR_PC_TELEMETRY_VMSTAT |
                    MR_PC_TELEMETRY_SWAPS | MR_PC_TELEMETRY_ZRAM;
    if ((m.valid_mask & anon_need) != anon_need) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "telemetry_missing");
        if (pc.res.batches == 0) {
            pc_set_stop("telemetry_missing");
            pc.phase_done = 1;
        }
        return 0;
    }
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
    pc.res.zram_room_physical_bytes = (int64_t)room_physical;
    pc.res.zram_room_logical_bytes = (int64_t)room_logical;
    pc.res.zram_unlimited = room_unlimited;
    pc.res.zram_ratio_centi = m.zram.healthy_swap_ratio_centi;
    pc.res.zram_healthy_devices = m.zram.healthy_count;
    pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
    if (m.zram.healthy_swap_count == 0 || m.zram.unhealthy_swap_count > 0) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "zram_unhealthy");
        return 0;
    }
    if (room_anon < 16ull * MIB) {
        pc.anon_blocked = 1;
        pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason, "zram_full");
        return 0;
    }
    struct mr_rs_anon_config acfg;
    mr_rs_anon_config_default(&acfg);
    acfg.min_inactive_anon_bytes = min_anon;
    for (;;) {
        int best = -1;
        int64_t best_score = 0;
        int saw_unknown = 0, saw_missing = 0, saw_high = 0;
        pc.candidate_audit_count = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            struct pc_scope *s = &pc.scopes[i];
            struct mr_pc_candidate_audit audit =
                pc_build_scope_audit(s, "anon", page_size);
            if (s->protected_reason != 0) {
                pc_copy(audit.reason, sizeof audit.reason, "protected");
            } else if (pc.enrollment_required && !s->enrolled) {
                pc_copy(audit.reason, sizeof audit.reason, "not_enrolled");
            } else if (s->anon_done || s->anon_batches >= 4) {
                pc_copy(audit.reason, sizeof audit.reason, "done");
            } else {
                pc_scope_protection_refresh(s);
                if (s->protected_reason != 0) {
                    pc_copy(audit.reason, sizeof audit.reason, "protected");
                } else {
                    struct mr_rs_anon_input in;
                    memset(&in, 0, sizeof in);
                    in.inactive_anon = s->inactive_anon;
                    in.active_anon = s->active_anon;
                    in.anon_bytes = s->anon;
                    in.refault_delta_pages = s->refault_anon_delta_pages;
                    in.refault_window_ms = s->refault_window_ms;
                    in.page_size = page_size;
                    in.local_psi = s->local_psi;
                    struct mr_rs_anon_score sc;
                    mr_rs_anon_scope_score(&acfg, &in, &sc);
                    audit.eligible = sc.eligible;
                    audit.score = sc.score;
                    pc_copy(audit.reason, sizeof audit.reason,
                            mr_rs_anon_reason_name(sc.reason));
                    if (sc.reason == MR_RS_ANON_NO_ANON)
                        s->anon_done = 1;
                    if (sc.reason == MR_RS_ANON_REFAULT_UNKNOWN)
                        saw_unknown = 1;
                    else if (sc.reason == MR_RS_ANON_TELEMETRY_MISSING)
                        saw_missing = 1;
                    else if (sc.reason == MR_RS_ANON_REFAULT_HIGH)
                        saw_high = 1;
                    if (sc.eligible && sc.score > best_score) {
                        best = i;
                        best_score = sc.score;
                        pc_copy(pc.pending_candidate_reason,
                                sizeof pc.pending_candidate_reason,
                                mr_rs_anon_reason_name(sc.reason));
                        pc.pending_candidate_score = sc.score;
                    }
                }
            }
            if (pc.candidate_audit_count < MR_PC_MAX_CANDIDATE_AUDIT)
                pc.candidate_audit[pc.candidate_audit_count++] = audit;
        }
        if (best < 0) {
            if (saw_unknown) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault_unknown");
                pc_set_stop("refault_unknown");
            } else if (saw_missing) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "telemetry_missing");
                pc_set_stop("telemetry_missing");
            } else if (saw_high) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault_high");
                pc_set_stop("refault_high");
            }
            return 0;
        }
        struct pc_scope *s = &pc.scopes[best];
        int64_t remaining_anon = pc.anon_budget - pc.anon_requested_total;
        int64_t remaining_max = pc.max_request - (int64_t)pc.res.requested_bytes;
        int64_t request = s->inactive_anon * 25 / 100;
        int64_t cap = 32 * (int64_t)MIB;
        if (pc.swap_in_rate > 3000 || m.zram.unhealthy_swap_count > 0) cap = 16 * (int64_t)MIB;
        if (m.zram.unhealthy_swap_count > 0 && room_anon < 256ull * MIB) cap = 8 * (int64_t)MIB;
        if (request > cap) request = cap;
        if (pc.target_kind != MR_PC_TARGET_NONE && gap > 0 && request > gap)
            request = gap;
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
        pc_copy(pc.pending_candidate_reason,
                sizeof pc.pending_candidate_reason, "ok");
        pc.pending_candidate_score = best_score;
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
    int64_t action_start_ms = pc_now_ms();
    int64_t batch_cap_before = pc.scopes[a->scope_index].batch_cap;
    int fd = mr_bal_exec_open_scope_rel(root, a->scope_name);
    if (fd < 0) {
        int err = errno;
        if (err == ENOENT || err == ENOTDIR)
            pc_set_stop("scope_gone");
        else if (err == EACCES || err == EPERM)
            pc_set_stop("scope_permission");
        else
            pc_set_stop("scope_open_failed");
        pc.scopes[a->scope_index].file_done = 1;
        pc.scopes[a->scope_index].anon_done = 1;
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
    int64_t scope_refault_delta_pages = -1;
    int64_t scope_refault_anon_delta_pages = -1;
    int64_t partial_observed = 0;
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
    int current_unreadable = 0;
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
            /* accepted_bytes is the backend's capped measured reduction.
             * Execution acceptance is tracked separately from accepted batch
             * counts, so concurrent allocations cannot turn a successful write
             * into not_accepted or partial. */
            accepted = (int64_t)er.accepted_bytes;
            partial_observed = (int64_t)er.observed_on_reject_bytes;
            pc.batches_accepted += er.batches_accepted;
            pc.res.batches_rejected += er.batches_rejected;
            if (er.scope_file_before >= 0 && er.scope_file_after >= 0 &&
                er.scope_file_before > er.scope_file_after)
                observed_file = er.scope_file_before - er.scope_file_after;
            const char *estop = pc_map_exec_stop(er.stop_reason);
            pc_set_stop(estop);
            current_unreadable = er.scope_current_before < 0 ||
                                 er.scope_current_after < 0;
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
            if (er.stop_reason != MR_BAL_EXEC_STOP_NONE &&
                er.stop_reason != MR_BAL_EXEC_STOP_ERROR) {
                pc_set_stop(pc_map_exec_stop(er.stop_reason));
                if (er.stop_reason == MR_BAL_EXEC_STOP_STALL ||
                    er.stop_reason == MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE ||
                    er.stop_reason == MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE ||
                    er.stop_reason == MR_BAL_EXEC_STOP_ZRAM_COST ||
                    er.stop_reason == MR_BAL_EXEC_STOP_SWAP_IO ||
                    er.stop_reason == MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE ||
                    er.stop_reason == MR_BAL_EXEC_STOP_UNKNOWN)
                    pc.phase_done = 1;
            } else if (er.status == MR_BAL_EXEC_NOT_DELEGATED)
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
        int need = MR_PC_TELEMETRY_PSI | MR_PC_TELEMETRY_VMSTAT |
                   MR_PC_TELEMETRY_SWAPS | MR_PC_TELEMETRY_ZRAM;
        if ((m_before.valid_mask & need) != need) {
            pc_set_stop("telemetry_missing");
            pc.anon_blocked = 1;
            pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                    "telemetry_missing");
            (void)close(fd);
            return 0;
        }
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
            pc.batches_accepted += ar.batches_accepted;
            pc.res.batches_rejected += ar.batches_rejected;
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
    if (a->kind == MR_PC_ACTION_FILE) {
        int64_t elapsed_ms = pc_now_ms() - action_start_ms;
        if (elapsed_ms < PC_REFAULT_WINDOW_MS)
            pc_sleep_ms(PC_REFAULT_WINDOW_MS - elapsed_ms);
    }
    (void)pc_read_scope_stats(root, a->scope_name, &after);
    int after_same_scope = after.readable &&
                           pc_stats_identity_same(&before, &after);
    if (after_same_scope && before.refault_file >= 0 &&
        after.refault_file >= 0) {
        if (!mr_ra_counter_delta(before.refault_file, after.refault_file,
                                 &scope_refault_delta_pages))
            scope_refault_delta_pages = -1;
    } else {
        scope_refault_delta_pages = -1;
    }
    if (after_same_scope && before.refault_anon >= 0 &&
        after.refault_anon >= 0) {
        if (!mr_ra_counter_delta(before.refault_anon, after.refault_anon,
                                 &scope_refault_anon_delta_pages))
            scope_refault_anon_delta_pages = -1;
    } else {
        scope_refault_anon_delta_pages = -1;
    }
    int next_streak = pc.no_progress_streak;
    int64_t observed_for_streak = a->kind == MR_PC_ACTION_FILE
        ? observed_file : observed_anon;
    int no_progress_stop = mr_rs_no_progress_step(pc.no_progress_streak,
                                                  observed_for_streak,
                                                  &next_streak);
    pc.no_progress_streak = next_streak;
    int64_t page_size_now = mr_pc_page_size();
    if (a->kind == MR_PC_ACTION_FILE) {
        if (scope_refault_delta_pages < 0) {
            /* Counter reset, missing field, incomplete sample or a replaced
             * scope is unknown; never silently treat it as zero progress. */
            pc_set_stop("refault");
            pc.phase_done = 1;
        } else if (scope_refault_delta_pages > 0 && page_size_now > 0) {
            int64_t limit_pages = (8LL * 1024LL * 1024LL) / page_size_now;
            if (limit_pages < 1) limit_pages = 1;
            if (scope_refault_delta_pages > limit_pages) {
                pc_set_stop("refault");
                pc.phase_done = 1;
            } else if (!pc.phase_done && after_same_scope &&
                       after.readable && after.file > 0) {
                int64_t window_ms =
                    (before.sampled_ms > 0 &&
                     after.sampled_ms > before.sampled_ms)
                        ? after.sampled_ms - before.sampled_ms : 0;
                struct mr_rs_config rcfg;
                mr_rs_config_default(&rcfg);
                if (mr_rs_recent_refault_high(
                        &rcfg, scope_refault_delta_pages, page_size_now,
                        window_ms, after.file)) {
                    pc_set_stop("refault_high");
                    pc.phase_done = 1;
                }
            }
        }
    } else if (a->kind == MR_PC_ACTION_ANON) {
        if (scope_refault_anon_delta_pages < 0) {
            pc.anon_blocked = 1;
            pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                    "refault_unknown");
            pc_set_stop("refault_unknown");
            pc.phase_done = 1;
        } else if (scope_refault_anon_delta_pages > 0 && page_size_now > 0) {
            int64_t limit_pages = (32LL * 1024LL * 1024LL) / page_size_now;
            if (limit_pages < 1) limit_pages = 1;
            if (scope_refault_anon_delta_pages > limit_pages) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault_high");
                pc_set_stop("refault_high");
                pc.phase_done = 1;
            }
        }
    }
    if (pc_read_machine(&m_after) == 0) {
        psi_after = m_after.psi_some_centi;
        if (psi_after > psi_peak) psi_peak = psi_after;
        struct mr_zram_delta zd;
        mr_zram_pool_delta(&m_before.zram, &m_after.zram, &zd);
        zram_orig_d = zd.orig;
        zram_compr_d = zd.compr;
        zram_used_d = zd.used;
        if (m_before.disk_swap_used_bytes >= 0 && m_after.disk_swap_used_bytes >= 0)
            disk_delta = m_after.disk_swap_used_bytes - m_before.disk_swap_used_bytes;
        if (m_before.pswpin >= 0 && m_after.pswpin >= m_before.pswpin)
            swap_in_d = m_after.pswpin - m_before.pswpin;
        if (m_before.pswpout >= 0 && m_after.pswpout >= m_before.pswpout)
            swap_out_d = m_after.pswpout - m_before.pswpout;
        if (m_before.refault_anon >= 0 && m_after.refault_anon >= m_before.refault_anon)
            refault_anon_d = m_after.refault_anon - m_before.refault_anon;
        if (m_before.refault_file >= 0 && m_after.refault_file >= m_before.refault_file)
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
            if (psi_after >= 0 && pc.psi_before >= 0 &&
                psi_after >= pc.psi_before + 300) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "psi_rose");
                pc_set_stop("psi_rose");
                pc.phase_done = 1;
            }
            if (refault_anon_d < 0) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault_unknown");
                pc_set_stop("refault_unknown");
                pc.phase_done = 1;
            } else if (refault_anon_d > 0 &&
                       mr_pc_page_size() > 0 &&
                       (uint64_t)refault_anon_d >
                           (32ull * MIB) / (uint64_t)mr_pc_page_size()) {
                pc.anon_blocked = 1;
                pc_copy(pc.anon_block_reason, sizeof pc.anon_block_reason,
                        "refault");
                pc_set_stop("refault");
                pc.phase_done = 1;
            }
            if (swap_out_d > (accepted / mr_pc_page_size()) * 2 + 1000) {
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
        } else {
            struct mr_rs_guard_input gi;
            memset(&gi, 0, sizeof gi);
            gi.psi_before_centi = psi_before;
            gi.psi_after_centi = psi_after;
            gi.swap_in_pages = swap_in_d;
            gi.swap_out_pages = swap_out_d;
            gi.refault_file_pages = refault_file_d;
            gi.accepted_bytes = accepted;
            gi.page_size = page_size_now;
            gi.no_progress_streak = pc.no_progress_streak;
            struct mr_rs_guard_result gr;
            if (mr_rs_guard_eval(&gi, &gr)) {
                pc_set_stop(mr_rs_guard_name(gr.stop));
                pc.phase_done = 1;
            }
        }
        if (no_progress_stop && !pc.phase_done) {
            pc_set_stop("no_progress");
            pc.phase_done = 1;
        }
        if (psi_after >= 0 &&
            (psi_after >= 2500 ||
             (pc.psi_before >= 0 && psi_after >= pc.psi_before + 800))) {
            pc_set_stop("pressure_worse");
            pc.phase_done = 1;
        }
        if (pc_target_met_now(&m_after)) {
            pc.res.target_met = 1;
            pc_set_stop("target_met");
            pc.phase_done = 1;
        }
    }
    if (current_unreadable && !mr_ra_stop_is_error(pc.res.stop)) {
        pc_set_stop("telemetry_missing");
        pc.phase_done = 1;
    }
    struct pc_scope *s = &pc.scopes[a->scope_index];
    int64_t action_duration_ms = pc_now_ms() - action_start_ms;
    if (action_duration_ms < 1) action_duration_ms = 1;
    s->refault_before_pages = before.refault_file;
    s->refault_after_pages = after_same_scope ? after.refault_file : -1;
    s->refault_delta_pages = scope_refault_delta_pages;
    s->refault_anon_before_pages = before.refault_anon;
    s->refault_anon_after_pages = after_same_scope ? after.refault_anon : -1;
    s->refault_anon_delta_pages = scope_refault_anon_delta_pages;
    s->refault_window_ms = action_duration_ms;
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
    if (after_same_scope) {
        pc_scope_apply_stats(s, &after);
        if (a->kind == MR_PC_ACTION_FILE && s->inactive_file < 8 * (int64_t)MIB)
            s->file_done = 1;
        if (a->kind == MR_PC_ACTION_ANON && s->inactive_anon < 16 * (int64_t)MIB)
            s->anon_done = 1;
    }
    pc.res.requested_bytes += (uint64_t)requested;
    pc.res.accepted_bytes += (uint64_t)accepted;
    pc.res.partial_observed_bytes += (uint64_t)partial_observed;
    pc.res.observed_file_bytes += (uint64_t)observed_file;
    pc.res.observed_anon_bytes += (uint64_t)observed_anon;
    pc.res.batches++;
    if (psi_before >= 0 &&
        (psi_before > pc.res.psi_before_centi || pc.res.psi_before_centi < 0))
        pc.res.psi_before_centi = psi_before;
    if (psi_after >= 0 && psi_after > pc.res.psi_after_centi)
        pc.res.psi_after_centi = psi_after;
    if (psi_peak >= 0 && psi_peak > pc.res.psi_peak_centi)
        pc.res.psi_peak_centi = psi_peak;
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
    int64_t batch_cap_after = batch_cap_before;
    if (requested > 0) {
        int64_t observed_for_cap = a->kind == MR_PC_ACTION_FILE
            ? observed_file : observed_anon;
        batch_cap_after = mr_rs_next_batch_cap(batch_cap_before, requested,
                                               accepted, observed_for_cap,
                                               8 * (int64_t)MIB,
                                               32 * (int64_t)MIB);
        s->batch_cap = batch_cap_after;
    }
    if (pc.batch_record_count < MR_PC_MAX_BATCH_RECORDS) {
        struct mr_pc_batch_record *br =
            &pc.batch_records[pc.batch_record_count++];
        memset(br, 0, sizeof *br);
        br->kind = a->kind;
        br->scope_index = a->scope_index;
        pc_copy(br->scope_name, sizeof br->scope_name, a->scope_name);
        pc_copy(br->scope_label, sizeof br->scope_label, a->scope_label);
        br->requested_bytes = requested;
        br->accepted_bytes = accepted;
        br->observed_file_bytes = observed_file;
        br->observed_anon_bytes = observed_anon;
        br->duration_ms = pc_now_ms() - action_start_ms;
        br->psi_before_centi = psi_before;
        br->psi_after_centi = psi_after;
        br->scope_inactive_file_before = before.inactive_file;
        br->scope_inactive_file_after = after.readable ? after.inactive_file : -1;
        br->scope_active_file_before = before.active_file;
        br->scope_active_file_after = after.readable ? after.active_file : -1;
        br->scope_dirty_before = before.file_dirty;
        br->scope_dirty_after = after.readable ? after.file_dirty : -1;
        br->scope_writeback_before = before.file_writeback;
        br->scope_writeback_after = after.readable ? after.file_writeback : -1;
        br->scope_events_high_before = before.events_high;
        br->scope_events_high_after = after.readable ? after.events_high : -1;
        br->scope_events_max_before = before.events_max;
        br->scope_events_max_after = after.readable ? after.events_max : -1;
        br->scope_events_oom_before = before.events_oom;
        br->scope_events_oom_after = after.readable ? after.events_oom : -1;
        br->scope_events_oom_kill_before = before.events_oom_kill;
        br->scope_events_oom_kill_after = after.readable ? after.events_oom_kill : -1;
        br->scope_refault_file_before = before.refault_file;
        br->scope_refault_file_after = after_same_scope ? after.refault_file : -1;
        br->scope_refault_delta_pages = scope_refault_delta_pages;
        br->scope_local_psi_before = before.local_psi;
        br->scope_local_psi_after = after.readable ? after.local_psi : -1;
        br->swap_in_pages = swap_in_d;
        br->swap_out_pages = swap_out_d;
        br->host_refault_file_pages = refault_file_d;
        br->zram_used_delta_bytes = zram_used_d;
        br->batch_cap_before = batch_cap_before;
        br->batch_cap_after = batch_cap_after;
        br->candidate_score = pc.pending_candidate_score;
        br->no_progress_streak = pc.no_progress_streak;
        pc_copy(br->candidate_reason, sizeof br->candidate_reason,
                pc.pending_candidate_reason);
        pc_copy(br->stop, sizeof br->stop, pc.stop);
    }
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
    pc.res.telemetry_valid = m.valid_mask;
    pc_update_peaks(&m);
    if (pc_target_met_now(&m)) {
        pc.res.target_met = 1;
        pc_set_stop("target_met");
        pc.phase_done = 1;
        return 0;
    }
    if ((m.valid_mask & MR_PC_TELEMETRY_PSI) && m.psi_some_centi >= 2500) {
        pc_set_stop("pressure_worse");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.res.batches >= pc.max_batches) {
        pc_set_stop("budget_spent");
        pc.phase_done = 1;
        return 0;
    }
    if (pc.max_request <= 0 || (int64_t)pc.res.requested_bytes >= pc.max_request) {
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
    int64_t last_used = m->mem_used;
    for (;;) {
        int64_t now = pc_now_ms();
        int64_t elapsed = now - start;
        if (elapsed >= 30000 && !done30) {
            pc.res.mem_available_30s = last_avail;
            pc.res.mem_used_30s = last_used;
            pc.res.settled_30s_delta = last_avail >= 0 ? last_avail - pc.mem_available_before : -1;
            done30 = 1;
        }
        if (elapsed >= 60000 && !done60) {
            pc.res.mem_available_60s = last_avail;
            pc.res.mem_used_60s = last_used;
            pc.res.settled_60s_delta = last_avail >= 0 ? last_avail - pc.mem_available_before : -1;
            done60 = 1;
        }
        if (elapsed >= 300000 && !done300) {
            pc.res.mem_available_300s = last_avail;
            pc.res.mem_used_300s = last_used;
            pc.res.settled_300s_delta = last_avail >= 0 ? last_avail - pc.mem_available_before : -1;
            done300 = 1;
        }
        if (now >= end) break;
        int64_t left = end - now;
        pc_sleep_ms(left < 250 ? left : 250);
        struct pc_machine sample;
        if (pc_read_machine(&sample) == 0) {
            last_avail = sample.mem_available;
            last_used = sample.mem_used;
            pc_update_peaks(&sample);
        }
    }
    pc.res.mem_available_settled = last_avail;
    pc.res.mem_used_settled = last_used;
    pc.res.mem_available_settled_delta =
        last_avail >= 0 ? last_avail - pc.mem_available_before : -1;
    pc.res.settle_ms_observed = pc_now_ms() - start;
}

static void pc_finish_scope_observation(void)
{
    const char *root = pc_scope_root();
    int used = 0;
    int file_ok = 1, anon_ok = 1, swap_ok = 1;
    int refault_file_ok = 1, refault_anon_ok = 1;
    int64_t file_b = 0, file_a = 0, anon_b = 0, anon_a = 0;
    int64_t swap_b = 0, swap_a = 0, refault_file = 0, refault_anon = 0;
    for (int i = 0; i < pc.scope_count; i++) {
        struct pc_scope *s = &pc.scopes[i];
        if (!s->used_file && !s->used_anon) continue;
        used++;
        if (!s->initial_readable) {
            file_ok = anon_ok = swap_ok = 0;
            refault_file_ok = refault_anon_ok = 0;
            continue;
        }
        struct pc_scope_stats st;
        if (pc_read_scope_stats(root, s->rel, &st) != 0) {
            file_ok = anon_ok = swap_ok = 0;
            refault_file_ok = refault_anon_ok = 0;
            continue;
        }
        if (s->initial_file >= 0 && st.file >= 0) {
            file_b += s->initial_file;
            file_a += st.file;
        } else {
            file_ok = 0;
        }
        if (s->initial_anon >= 0 && st.anon >= 0) {
            anon_b += s->initial_anon;
            anon_a += st.anon;
        } else {
            anon_ok = 0;
        }
        if (s->initial_swap_current >= 0 && st.swap_current >= 0) {
            swap_b += s->initial_swap_current;
            swap_a += st.swap_current;
        } else {
            swap_ok = 0;
        }
        int64_t rf_delta = -1, ra_delta = -1;
        if (mr_ra_counter_delta(s->initial_refault_file, st.refault_file,
                                &rf_delta))
            refault_file += rf_delta;
        else
            refault_file_ok = 0;
        if (mr_ra_counter_delta(s->initial_refault_anon, st.refault_anon,
                                &ra_delta))
            refault_anon += ra_delta;
        else
            refault_anon_ok = 0;
    }
    if (used == 0) {
        file_ok = anon_ok = swap_ok = 0;
        refault_file_ok = refault_anon_ok = 0;
    }
    pc.res.scope_observation_valid =
        (file_ok || anon_ok || swap_ok || refault_file_ok || refault_anon_ok)
            ? 1 : 0;
    if (file_ok) {
        pc.res.scope_file_before_bytes = file_b;
        pc.res.scope_file_after_bytes = file_a;
        pc.res.scope_file_delta_bytes = file_a - file_b;
    } else {
        pc.res.scope_file_before_bytes = -1;
        pc.res.scope_file_after_bytes = -1;
        pc.res.scope_file_delta_bytes = -1;
    }
    if (anon_ok) {
        pc.res.scope_anon_before_bytes = anon_b;
        pc.res.scope_anon_after_bytes = anon_a;
        pc.res.scope_anon_delta_bytes = anon_a - anon_b;
    } else {
        pc.res.scope_anon_before_bytes = -1;
        pc.res.scope_anon_after_bytes = -1;
        pc.res.scope_anon_delta_bytes = -1;
    }
    if (swap_ok) {
        pc.res.scope_swap_before_bytes = swap_b;
        pc.res.scope_swap_after_bytes = swap_a;
        pc.res.scope_swap_delta_bytes = swap_a - swap_b;
    } else {
        pc.res.scope_swap_before_bytes = -1;
        pc.res.scope_swap_after_bytes = -1;
        pc.res.scope_swap_delta_bytes = -1;
    }
    if (refault_file_ok)
        pc.res.scope_refault_file_pages = refault_file;
    else
        pc.res.scope_refault_file_pages = -1;
    if (refault_anon_ok)
        pc.res.scope_refault_anon_pages = refault_anon;
    else
        pc.res.scope_refault_anon_pages = -1;
}

static void pc_finish_zram_devices(const struct mr_zram_pool *after)
{
    pc.res.zram_device_count = 0;
    int count = 0;
    if (after != NULL) {
        for (int i = 0; i < after->count && count < MR_PC_MAX_ZRAM_DEVICES; i++) {
            const struct mr_zram_dev *a = &after->dev[i];
            const struct mr_zram_dev *b = mr_zram_pool_find(&pc.zram_before, a->name);
            (void)mr_ra_zram_device_delta(b, a, &pc.res.zram_devices[count]);
            count++;
        }
        for (int i = 0; i < pc.zram_before.count && count < MR_PC_MAX_ZRAM_DEVICES; i++) {
            const struct mr_zram_dev *b = &pc.zram_before.dev[i];
            if (mr_zram_pool_find(after, b->name) != NULL) continue;
            (void)mr_ra_zram_device_delta(b, NULL, &pc.res.zram_devices[count]);
            count++;
        }
    } else {
        for (int i = 0; i < pc.zram_before.count && count < MR_PC_MAX_ZRAM_DEVICES; i++) {
            (void)mr_ra_zram_device_delta(&pc.zram_before.dev[i], NULL,
                                          &pc.res.zram_devices[count]);
            count++;
        }
    }
    pc.res.zram_device_count = count;
}

static const char *pc_legacy_outcome_name_for(int outcome)
{
    switch (outcome) {
    case MR_PC_OUTCOME_TARGET_MET: return "target_met";
    case MR_PC_OUTCOME_PARTIAL_GAIN: return "partial_gain";
    case MR_PC_OUTCOME_NO_MEASURED_GAIN: return "no_measured_gain";
    case MR_PC_OUTCOME_REFUSED: return "refused";
    case MR_PC_OUTCOME_CANCELLED: return "cancelled";
    case MR_PC_OUTCOME_ERROR: return "error";
    case MR_PC_OUTCOME_TELEMETRY_MISSING: return "telemetry_missing";
    default: return "none";
    }
}

static int pc_finish_v2(struct mr_pc_result_v2 *out)
{
    struct pc_machine m;
    int have_after = pc_read_machine(&m) == 0;
    if (have_after) {
        pc_update_peaks(&m);
        pc.res.telemetry_valid |= m.valid_mask;
        pc.res.mem_available_after = m.mem_available;
        pc.res.mem_free_after = m.mem_free;
        pc.res.cached_after = m.cached;
        pc.res.anon_pages_after = m.anon_pages;
        pc.res.swap_free_after = m.swap_free;
        pc.res.mem_used_after = m.mem_used;
        pc.res.swap_cached_after = m.swap_cached;
        if (m.zram.any_readable) {
            pc.res.zram_orig_after = m.zram.total_orig;
            pc.res.zram_compr_after = m.zram.total_compr;
            pc.res.zram_used_after = m.zram.total_used;
            pc.res.zram_ratio_centi = m.zram.healthy_swap_compr > 0
                                          ? m.zram.healthy_swap_ratio_centi : -1;
        } else {
            pc.res.zram_orig_after = pc.res.zram_compr_after = pc.res.zram_used_after = -1;
            pc.res.zram_ratio_centi = -1;
        }
        pc.res.zram_swap_used_after = m.zram.swaps_readable ? m.zram_swap_used_bytes : -1;
        pc.res.disk_swap_used_after = m.zram.swaps_readable ? m.disk_swap_used_bytes : -1;
        if (m.psi_some_centi >= 0) pc.res.psi_after_centi = m.psi_some_centi;
        if (m.psi_some_centi >= 0 && m.psi_some_centi > pc.res.psi_peak_centi)
            pc.res.psi_peak_centi = m.psi_some_centi;
        uint64_t room_anon = 0, room_logical = 0, room_physical = 0;
        int room_unlimited = 0;
        (void)mr_zram_pool_room(&m.zram, 256ull * MIB, 120,
                                &room_anon, &room_logical, &room_physical,
                                &room_unlimited);
        if (m.zram.any_readable) {
            pc.res.zram_room_anon_bytes = (int64_t)room_anon;
            pc.res.zram_room_physical_bytes = (int64_t)room_physical;
            pc.res.zram_room_logical_bytes = (int64_t)room_logical;
            pc.res.zram_unlimited = room_unlimited;
        } else {
            pc.res.zram_room_anon_bytes = -1;
            pc.res.zram_room_physical_bytes = -1;
            pc.res.zram_room_logical_bytes = -1;
            pc.res.zram_unlimited = 0;
        }
        pc.res.zram_healthy_devices = m.zram.healthy_count;
        pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
        pc.res.target_gap_after = pc_target_gap(&m);
        if (pc_target_met_now(&m)) pc.res.target_met = 1;
    }
    if (have_after && pc.res.zram_orig_before >= 0 && pc.res.zram_orig_after >= 0)
        pc.res.zram_orig_delta = pc.res.zram_orig_after - pc.res.zram_orig_before;
    else pc.res.zram_orig_delta = -1;
    if (have_after && pc.res.zram_compr_before >= 0 && pc.res.zram_compr_after >= 0)
        pc.res.zram_compr_delta = pc.res.zram_compr_after - pc.res.zram_compr_before;
    else pc.res.zram_compr_delta = -1;
    if (have_after && pc.res.zram_used_before >= 0 && pc.res.zram_used_after >= 0)
        pc.res.zram_used_delta = pc.res.zram_used_after - pc.res.zram_used_before;
    else pc.res.zram_used_delta = -1;
    if (have_after && pc.res.disk_swap_used_before >= 0 && pc.res.disk_swap_used_after >= 0)
        pc.res.disk_swap_used_delta = pc.res.disk_swap_used_after - pc.res.disk_swap_used_before;
    else pc.res.disk_swap_used_delta = -1;
    if (have_after && pc.res.zram_swap_used_before >= 0 && pc.res.zram_swap_used_after >= 0)
        pc.res.zram_swap_used_delta = pc.res.zram_swap_used_after - pc.res.zram_swap_used_before;
    else pc.res.zram_swap_used_delta = -1;
    if (have_after && pc.res.swap_cached_before >= 0 && pc.res.swap_cached_after >= 0)
        pc.res.swap_cached_delta = pc.res.swap_cached_after - pc.res.swap_cached_before;
    else pc.res.swap_cached_delta = -1;
    {
        const char *root = pc_scope_root();
        int64_t sum = 0;
        int any = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            struct pc_scope_stats st;
            if (pc_read_scope_stats(root, pc.scopes[i].rel, &st) == 0 &&
                st.swapcached >= 0) {
                sum += st.swapcached;
                any = 1;
            }
        }
        pc.res.scope_swapcached_after = any ? sum : -1;
    }
    /* R19-A: no net estimate is derived from global ZRAM deltas.  The old
     * fields stay explicitly unknown for schema-1 compatibility. */
    pc.res.anon_net_estimate_bytes = -1;
    pc.res.total_net_estimate_bytes = -1;
    pc_finish_scope_observation();
    pc_finish_zram_devices(have_after ? &m.zram : NULL);
    if (have_after && pc.res.mem_free_before >= 0 && pc.res.mem_free_after >= 0)
        pc.res.host_mem_free_delta = pc.res.mem_free_after - pc.res.mem_free_before;
    else
        pc.res.host_mem_free_delta = -1;
    pc.res.host_observation_valid =
        (have_after && pc.res.mem_available_before >= 0 &&
         pc.res.mem_available_after >= 0) ? 1 : 0;
    pc.res.causal_attribution_possible = mr_ra_causal_attribution_possible();
    if (pc.cfg.settle_ms > 0 && !pc.cancelled && have_after)
        pc_settle(&m);
    pc.res.mem_available_peak = pc.mem_available_peak;
    pc.res.psi_peak_centi = pc.psi_peak;
    if (have_after && pc.res.mem_available_before >= 0 && pc.res.mem_available_after >= 0) {
        pc.res.mem_available_delta = pc.res.mem_available_after - pc.res.mem_available_before;
        pc.res.mem_available_peak_delta = pc.mem_available_peak - pc.res.mem_available_before;
    } else {
        pc.res.mem_available_delta = -1;
        pc.res.mem_available_peak_delta = -1;
    }
    {
        int64_t host_delta = -1;
        pc.res.swap_in_pages =
            have_after && mr_ra_counter_delta(pc.host_swap_in_before,
                                              m.pswpin, &host_delta)
                ? host_delta : -1;
        pc.res.swap_out_pages =
            have_after && mr_ra_counter_delta(pc.host_swap_out_before,
                                              m.pswpout, &host_delta)
                ? host_delta : -1;
        pc.res.refault_anon_pages =
            have_after && mr_ra_counter_delta(pc.host_refault_anon_before,
                                              m.refault_anon, &host_delta)
                ? host_delta : -1;
        pc.res.refault_file_pages =
            have_after && mr_ra_counter_delta(pc.host_refault_file_before,
                                              m.refault_file, &host_delta)
                ? host_delta : -1;
        int after_vmstat = have_after &&
            (m.valid_mask & MR_PC_TELEMETRY_VMSTAT) ? 1 : 0;
        pc.res.host_counter_samples = pc.host_counter_begin_valid + after_vmstat;
    }
    pc.res.duration_ms = pc_now_ms() - pc.start_ms;
    if (pc.res.stop[0] == '\0') {
        if (pc.res.batches == 0) pc_set_stop("no_target");
        else pc_set_stop("none");
    }
    if (pc.res.target_gap_after < 0) pc.res.target_gap_after = pc.res.target_gap_before;
    pc.res.target_gap_bytes = (uint64_t)(pc.res.target_gap_after > 0 ? pc.res.target_gap_after : 0);
    int stop_error = mr_ra_stop_is_error(pc.res.stop);
    int stop_early = strcmp(pc.res.stop, "pressure_worse") == 0 ||
                     strcmp(pc.res.stop, "pressure_baseline") == 0 ||
                     strcmp(pc.res.stop, "refault") == 0 ||
                     strcmp(pc.res.stop, "refault_high") == 0 ||
                     strcmp(pc.res.stop, "refault_unknown") == 0 ||
                     strcmp(pc.res.stop, "swap_io") == 0 ||
                     strcmp(pc.res.stop, "disk_swap_active") == 0 ||
                     strcmp(pc.res.stop, "zram_unhealthy") == 0 ||
                     strcmp(pc.res.stop, "zram_cost") == 0 ||
                     strcmp(pc.res.stop, "no_gain") == 0 ||
                     strcmp(pc.res.stop, "no_progress") == 0 ||
                     strcmp(pc.res.stop, "no_anon") == 0 ||
                     strcmp(pc.res.stop, "psi_rose") == 0 ||
                     strcmp(pc.res.stop, "telemetry_missing") == 0;
    struct mr_ra_exec_facts facts;
    memset(&facts, 0, sizeof facts);
    facts.cancelled = pc.cancelled;
    facts.error = stop_error;
    facts.telemetry_missing = strcmp(pc.res.stop, "telemetry_missing") == 0;
    if (strcmp(pc.res.stop, "refault_unknown") == 0)
        facts.telemetry_missing = 1;
    facts.refused = pc.res.batches == 0 && !facts.cancelled && !facts.error &&
                    !facts.telemetry_missing &&
                    mr_ra_stop_is_refusal(pc.res.stop);
    facts.requested_bytes = pc.res.requested_bytes;
    facts.accepted_bytes = pc.res.accepted_bytes;
    facts.batches = pc.res.batches;
    facts.batches_accepted = pc.batches_accepted;
    facts.batches_rejected = pc.res.batches_rejected > 0
                                 ? (uint64_t)pc.res.batches_rejected : 0;
    facts.partial_observed_bytes = pc.res.partial_observed_bytes;
    pc.res.execution_outcome = mr_ra_classify_execution(&facts);
    pc_copy(pc.res.execution_outcome_name, sizeof pc.res.execution_outcome_name,
            mr_ra_exec_outcome_name(pc.res.execution_outcome));
    int64_t measured = (int64_t)(pc.res.observed_file_bytes +
                                 pc.res.observed_anon_bytes);
    if (pc.cancelled)
        pc.res.outcome = MR_PC_OUTCOME_CANCELLED;
    else if (stop_error)
        pc.res.outcome = MR_PC_OUTCOME_ERROR;
    else if (pc.res.target_met)
        pc.res.outcome = MR_PC_OUTCOME_TARGET_MET;
    else if (pc.res.batches == 0)
        pc.res.outcome = (strcmp(pc.res.stop, "telemetry_missing") == 0 ||
                          strcmp(pc.res.stop, "refault_unknown") == 0)
                             ? MR_PC_OUTCOME_TELEMETRY_MISSING
                             : MR_PC_OUTCOME_REFUSED;
    else if (measured > 0)
        pc.res.outcome = MR_PC_OUTCOME_PARTIAL_GAIN;
    else
        pc.res.outcome = MR_PC_OUTCOME_NO_MEASURED_GAIN;
    pc_copy(pc.res.outcome_name, sizeof pc.res.outcome_name,
            pc_legacy_outcome_name_for(pc.res.outcome));
    if (pc.cancelled) {
        pc.res.status = MR_PC_STOPPED;
    } else if (stop_error) {
        pc.res.status = MR_PC_ERROR;
    } else if (pc.res.target_met) {
        pc.res.status = MR_PC_OK;
    } else if (pc.res.batches == 0) {
        pc.res.status = MR_PC_REFUSED;
    } else if (pc.res.execution_outcome == MR_RA_EXEC_ACCEPTED &&
               pc.res.accepted_bytes > 0 && measured > 0 &&
               pc.target_kind == MR_PC_TARGET_NONE && !stop_early) {
        pc.res.status = MR_PC_OK;
    } else {
        pc.res.status = MR_PC_PARTIAL;
    }
    pc.finished = 1;
    pc_lock_release();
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
    cfg->target_kind = MR_PC_TARGET_NONE;
    cfg->reserve_percent = 0;
}

static void pc_result_init_unknown(struct mr_pc_result_v2 *r)
{
    memset(r, 0, sizeof *r);
    r->mem_total_before = r->mem_available_before = r->mem_free_before = -1;
    r->cached_before = r->anon_pages_before = r->swap_free_before = -1;
    r->mem_available_after = r->mem_free_after = r->cached_after = -1;
    r->anon_pages_after = r->swap_free_after = -1;
    r->mem_available_peak = r->mem_available_settled = -1;
    r->mem_available_30s = r->mem_available_60s = r->mem_available_300s = -1;
    r->mem_available_delta = r->mem_available_peak_delta = -1;
    r->mem_available_settled_delta = -1;
    r->settled_30s_delta = r->settled_60s_delta = r->settled_300s_delta = -1;
    r->zram_orig_before = r->zram_compr_before = r->zram_used_before = -1;
    r->zram_orig_after = r->zram_compr_after = r->zram_used_after = -1;
    r->zram_orig_delta = r->zram_compr_delta = r->zram_used_delta = -1;
    r->disk_swap_used_before = r->disk_swap_used_after = r->disk_swap_used_delta = -1;
    r->psi_before_centi = r->psi_after_centi = r->psi_peak_centi = -1;
    r->swap_in_pages = r->swap_out_pages = -1;
    r->refault_anon_pages = r->refault_file_pages = -1;
    r->settle_ms_observed = -1;
    r->zram_room_anon_bytes = r->zram_ratio_centi = -1;
    r->zram_healthy_devices = r->zram_unhealthy_devices = -1;
    r->anon_net_estimate_bytes = r->total_net_estimate_bytes = -1;
    r->mem_used_before = r->mem_used_after = r->mem_used_settled = -1;
    r->mem_used_30s = r->mem_used_60s = r->mem_used_300s = -1;
    r->target_gap_before = r->target_gap_after = -1;
    r->swap_cached_before = r->swap_cached_after = r->swap_cached_delta = -1;
    r->scope_swapcached_before = r->scope_swapcached_after = -1;
    r->zram_room_physical_bytes = r->zram_room_logical_bytes = -1;
    r->zram_swap_used_before = r->zram_swap_used_after = r->zram_swap_used_delta = -1;
    r->dynamic_budget_bytes = r->candidate_file_bytes = r->candidate_anon_bytes = -1;
    r->outcome = MR_PC_OUTCOME_NONE;
    pc_copy(r->outcome_name, sizeof r->outcome_name, "none");
    r->execution_outcome = MR_RA_EXEC_NONE;
    pc_copy(r->execution_outcome_name, sizeof r->execution_outcome_name, "none");
    r->scope_observation_valid = 0;
    r->scope_file_before_bytes = r->scope_file_after_bytes = r->scope_file_delta_bytes = -1;
    r->scope_anon_before_bytes = r->scope_anon_after_bytes = r->scope_anon_delta_bytes = -1;
    r->scope_swap_before_bytes = r->scope_swap_after_bytes = r->scope_swap_delta_bytes = -1;
    r->scope_refault_file_pages = r->scope_refault_anon_pages = -1;
    pc_copy(r->scope_observation_source, sizeof r->scope_observation_source,
            "cgroup memory.*");
    pc_copy(r->scope_observation_window, sizeof r->scope_observation_window,
            "before/after");
    r->host_observation_valid = 0;
    r->host_mem_free_delta = -1;
    pc_copy(r->host_observation_source, sizeof r->host_observation_source,
            "proc meminfo/vmstat/pressure/swaps+zram");
    pc_copy(r->host_observation_window, sizeof r->host_observation_window,
            "before/after;+30/60/300s");
    pc_copy(r->host_counter_window, sizeof r->host_counter_window,
            "round_before_after");
    r->host_counter_samples = 0;
    r->causal_attribution_possible = mr_ra_causal_attribution_possible();
    r->zram_device_count = 0;
    memset(r->zram_devices, 0, sizeof r->zram_devices);
}

int mr_pc_begin(const struct mr_pc_config *cfg)
{
    if (pc_lock_acquire() != 0) {
        if (!pc.active || pc.finished) {
            memset(&pc, 0, sizeof pc);
            pc_result_init_unknown(&pc.res);
            pc.res.status = MR_PC_REFUSED;
            pc.res.outcome = MR_PC_OUTCOME_REFUSED;
            pc_copy(pc.res.outcome_name, sizeof pc.res.outcome_name, "refused");
            pc.res.execution_outcome = MR_RA_EXEC_REFUSED;
            pc_copy(pc.res.execution_outcome_name,
                    sizeof pc.res.execution_outcome_name, "refused");
            pc_set_stop("busy");
            pc.finished = 1;
        }
        return -1;
    }
    memset(&pc, 0, sizeof pc);
    pc_result_init_unknown(&pc.res);
    mr_pc_config_default(&pc.cfg);
    if (cfg != NULL) pc.cfg = *cfg;
    if (pc.cfg.mode < MR_PC_QUICK || pc.cfg.mode > MR_PC_DEEP)
        pc.cfg.mode = MR_PC_SMART;
    pc.target_kind = pc.cfg.target_kind;
    if (pc.target_kind < MR_PC_TARGET_NONE || pc.target_kind > MR_PC_TARGET_AVAILABLE)
        pc.target_kind = MR_PC_TARGET_NONE;
    if (pc.target_kind == MR_PC_TARGET_NONE && pc.cfg.target_bytes > 0)
        pc.target_kind = MR_PC_TARGET_AVAILABLE;
    if (pc.target_kind == MR_PC_TARGET_NONE && pc.cfg.target_bytes == 0) {
        if (pc.cfg.mode == MR_PC_SMART) {
            pc.target_kind = MR_PC_TARGET_USED;
            pc.cfg.target_bytes = 9ull * GIB;
        } else if (pc.cfg.mode == MR_PC_DEEP) {
            pc.target_kind = MR_PC_TARGET_USED;
            pc.cfg.target_bytes = 8ull * GIB;
        }
    }
    if (pc.target_kind != MR_PC_TARGET_NONE && pc.cfg.target_bytes == 0) {
        pc.cfg.target_bytes = pc.cfg.mode == MR_PC_DEEP ? 8ull * GIB : 9ull * GIB;
    }
    pc.target = (int64_t)pc.cfg.target_bytes;
    pc.max_request = (int64_t)pc.cfg.max_request_bytes;
    pc.max_batches = pc.cfg.max_batches;
    pc.allow_anon = pc.cfg.allow_anon;
    if (pc.allow_anon < 0) pc.allow_anon = 0;
    if (pc.cfg.mode == MR_PC_QUICK) pc.allow_anon = 0;
    pc.res.mode = pc.cfg.mode;
    pc.res.target_kind = pc.target_kind;
    pc.res.target_bytes = (uint64_t)(pc.target > 0 ? pc.target : 0);
    pc.start_ms = pc_now_ms();
    struct pc_machine m;
    if (pc_read_machine(&m) != 0) {
        pc_set_stop("telemetry_missing");
        pc.res.outcome = MR_PC_OUTCOME_TELEMETRY_MISSING;
        pc_copy(pc.res.outcome_name, sizeof pc.res.outcome_name,
                "telemetry_missing");
        pc.res.execution_outcome = MR_RA_EXEC_TELEMETRY_MISSING;
        pc_copy(pc.res.execution_outcome_name,
                sizeof pc.res.execution_outcome_name, "telemetry_missing");
        pc.res.status = MR_PC_REFUSED;
        pc.phase_done = 1;
        pc.finished = 1;
        pc_lock_release();
        return -1;
    }
    pc.zram_before = m.zram;
    pc.res.telemetry_valid = m.valid_mask;
    pc.host_swap_in_before = m.pswpin;
    pc.host_swap_out_before = m.pswpout;
    pc.host_refault_anon_before = m.refault_anon;
    pc.host_refault_file_before = m.refault_file;
    pc.host_counter_begin_valid =
        (m.valid_mask & MR_PC_TELEMETRY_VMSTAT) ? 1 : 0;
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
    pc.res.mem_used_before = m.mem_used;
    pc.res.swap_cached_before = m.swap_cached;
    if (m.zram.any_readable) {
        pc.res.zram_orig_before = m.zram.total_orig;
        pc.res.zram_compr_before = m.zram.total_compr;
        pc.res.zram_used_before = m.zram.total_used;
        pc.res.zram_ratio_centi = m.zram.healthy_swap_compr > 0
                                      ? m.zram.healthy_swap_ratio_centi : -1;
    } else {
        pc.res.zram_orig_before = pc.res.zram_compr_before = pc.res.zram_used_before = -1;
        pc.res.zram_ratio_centi = -1;
    }
    pc.res.zram_swap_used_before = m.zram.swaps_readable ? m.zram_swap_used_bytes : -1;
    pc.res.disk_swap_used_before = m.zram.swaps_readable ? m.disk_swap_used_bytes : -1;
    pc.res.psi_before_centi = m.psi_some_centi;
    pc.res.psi_peak_centi = m.psi_some_centi;
    pc.res.zram_healthy_devices = m.zram.healthy_count;
    pc.res.zram_unhealthy_devices = m.zram.unhealthy_count;
    pc.res.target_gap_before = pc_target_gap(&m);
    pc_scan_scopes();
    {
        int64_t sum = 0;
        int any = 0;
        for (int i = 0; i < pc.scope_count; i++) {
            if (pc.scopes[i].swapcached >= 0) {
                sum += pc.scopes[i].swapcached;
                any = 1;
            }
        }
        pc.res.scope_swapcached_before = any ? sum : -1;
    }
    /* R18 adaptive budget: derive the round ceiling from real candidate
     * capacity, target gap, ZRAM room and the single-round hard safety cap.
     * The old fixed 512 MiB / 2 GiB / 4 GiB mode caps are gone. */
    int64_t cand_file = 0, cand_anon = 0;
    for (int i = 0; i < pc.scope_count; i++) {
        struct pc_scope *s = &pc.scopes[i];
        if (s->protected_reason != 0) continue;
        if (pc.enrollment_required && !s->enrolled) continue;
        if (s->inactive_file > 0) cand_file += s->inactive_file;
        if (pc.allow_anon && s->inactive_anon > 0) cand_anon += s->inactive_anon;
    }
    uint64_t room_anon = 0, room_logical = 0, room_physical = 0;
    int room_unlimited = 0;
    (void)mr_zram_pool_room(&m.zram, 256ull * MIB, 120,
                            &room_anon, &room_logical, &room_physical,
                            &room_unlimited);
    if (m.zram.any_readable) {
        pc.res.zram_room_anon_bytes = (int64_t)room_anon;
        pc.res.zram_room_physical_bytes = (int64_t)room_physical;
        pc.res.zram_room_logical_bytes = (int64_t)room_logical;
        pc.res.zram_unlimited = room_unlimited;
    } else {
        pc.res.zram_room_anon_bytes = -1;
        pc.res.zram_room_physical_bytes = -1;
        pc.res.zram_room_logical_bytes = -1;
        pc.res.zram_unlimited = 0;
    }
    int64_t cand_total = cand_file;
    if (pc.allow_anon) {
        int64_t anon_room = (int64_t)room_anon;
        int64_t anon_cap = cand_anon < anon_room ? cand_anon : anon_room;
        cand_total += anon_cap;
    }
    int64_t hard = (int64_t)PC_HARD_MAX_REQUEST_BYTES;
    int64_t dynamic = cand_total;
    int64_t gap = pc_target_gap(&m);
    if (pc.target_kind != MR_PC_TARGET_NONE && gap > 0 && dynamic > gap)
        dynamic = gap;
    if (dynamic > hard) dynamic = hard;
    if (pc.cfg.max_request_bytes > 0) {
        int64_t user_max = (int64_t)pc.cfg.max_request_bytes;
        if (user_max > hard) user_max = hard;
        if (dynamic > user_max) dynamic = user_max;
    }
    if (dynamic < 0) dynamic = 0;
    pc.max_request = dynamic;
    pc.file_budget = pc.allow_anon ? (cand_file < dynamic ? cand_file : dynamic) : dynamic;
    pc.anon_budget = pc.allow_anon ? (cand_anon < dynamic ? cand_anon : dynamic) : 0;
    if (pc.max_batches == 0) {
        int64_t need = (dynamic + (int64_t)(32ull * MIB) - 1) / (int64_t)(32ull * MIB) + 4;
        if (need < 16) need = 16;
        if (need > (int64_t)PC_HARD_MAX_BATCHES) need = (int64_t)PC_HARD_MAX_BATCHES;
        pc.max_batches = (uint32_t)need;
    } else if (pc.max_batches > PC_HARD_MAX_BATCHES) {
        pc.max_batches = PC_HARD_MAX_BATCHES;
    }
    pc.res.dynamic_budget_bytes = pc.max_request;
    pc.res.candidate_file_bytes = cand_file;
    pc.res.candidate_anon_bytes = cand_anon;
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
        pc_set_stop(pc.res.batches == 0 ? "no_target" : "none");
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

int mr_pc_finish_v2(struct mr_pc_result_v2 *out)
{
    if (!pc.active) return -1;
    if (pc.finished) {
        if (out != NULL) *out = pc.res;
        return 0;
    }
    return pc_finish_v2(out);
}

int mr_pc_finish(struct mr_pc_result *out)
{
    struct mr_pc_result_v2 tmp;
    int rc = mr_pc_finish_v2(&tmp);
    if (rc == 0 && out != NULL) *out = tmp.legacy;
    return rc;
}

void mr_pc_cancel(void) { if (pc.active && !pc.finished) pc.cancelled = 1; }
int mr_pc_busy(void)
{
    return pc_inproc_busy || (pc.active && !pc.finished);
}
const struct mr_pc_result *mr_pc_last(void) { return &pc.res.legacy; }
const struct mr_pc_result_v2 *mr_pc_last_v2(void) { return &pc.res; }

const char *mr_pc_stop_name(const struct mr_pc_result *r)
{
    if (r == NULL || r->stop[0] == '\0') return "none";
    return r->stop;
}

const char *mr_pc_stop_name_v2(const struct mr_pc_result_v2 *r)
{
    if (r == NULL) return "none";
    return mr_pc_stop_name(&r->legacy);
}

const char *mr_pc_outcome_name(const struct mr_pc_result *r)
{
    if (r == NULL) return "none";
    if (r->outcome_name[0] != '\0') return r->outcome_name;
    return pc_legacy_outcome_name_for(r->outcome);
}

const char *mr_pc_outcome_name_v2(const struct mr_pc_result_v2 *r)
{
    if (r == NULL) return "none";
    return mr_pc_outcome_name(&r->legacy);
}

const char *mr_pc_execution_outcome_name(const struct mr_pc_result_v2 *r)
{
    if (r == NULL) return "none";
    if (r->execution_outcome_name[0] != '\0')
        return r->execution_outcome_name;
    return mr_ra_exec_outcome_name(r->execution_outcome);
}

const char *mr_pc_target_kind_name(int kind)
{
    if (kind == MR_PC_TARGET_USED) return "used";
    if (kind == MR_PC_TARGET_AVAILABLE) return "available";
    return "none";
}

const char *mr_pc_kernel_release(void)
{
    static char release[128];
    static int ready;
    if (!ready) {
        ready = 1;
        struct utsname u;
        if (uname(&u) == 0)
            snprintf(release, sizeof release, "%s", u.release);
        else
            release[0] = '\0';
    }
    return release;
}

int mr_pc_cgroup_v2_capable(void)
{
    if (access("/sys/fs/cgroup", F_OK) != 0) return -1;
    if (access("/sys/fs/cgroup/cgroup.controllers", R_OK) == 0) return 1;
    return 0;
}

int mr_pc_batch_count(void) { return pc.batch_record_count; }

int mr_pc_batch_get(int index, struct mr_pc_batch_record *out)
{
    if (out == NULL || index < 0 || index >= pc.batch_record_count) return -1;
    *out = pc.batch_records[index];
    return 0;
}

const char *mr_pc_candidate_reason(void)
{
    return pc.pending_candidate_reason;
}

int64_t mr_pc_candidate_score(void)
{
    return pc.pending_candidate_score;
}

int mr_pc_candidate_count(void) { return pc.candidate_audit_count; }

int mr_pc_candidate_get(int index, struct mr_pc_candidate_audit *out)
{
    if (out == NULL || index < 0 || index >= pc.candidate_audit_count) return -1;
    *out = pc.candidate_audit[index];
    return 0;
}

int mr_pc_batches_json(char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_writer_append(&w, "[");
    for (int i = 0; i < pc.batch_record_count; i++) {
        const struct mr_pc_batch_record *b = &pc.batch_records[i];
        char scope[1537], label[769], reason[385], stop[385];
        mr_ra_json_escape(b->scope_name, scope, sizeof scope);
        mr_ra_json_escape(b->scope_label, label, sizeof label);
        mr_ra_json_escape(b->candidate_reason, reason, sizeof reason);
        mr_ra_json_escape(b->stop, stop, sizeof stop);
        if (i > 0) mr_ra_writer_append(&w, ",");
        mr_ra_writer_append(&w, "{");
        mr_ra_writer_appendf(&w,
            "\"kind\":%d,\"scope\":\"%s\",\"scope_label\":\"%s\","
            "\"requested_bytes\":%lld,\"accepted_bytes\":%lld,",
            b->kind, scope, label,
            (long long)b->requested_bytes, (long long)b->accepted_bytes);
        mr_ra_writer_appendf(&w,
            "\"observed_file_bytes\":%lld,\"observed_anon_bytes\":%lld,"
            "\"duration_ms\":%lld,\"psi_before_centi\":%lld,"
            "\"psi_after_centi\":%lld,",
            (long long)b->observed_file_bytes, (long long)b->observed_anon_bytes,
            (long long)b->duration_ms, (long long)b->psi_before_centi,
            (long long)b->psi_after_centi);
        mr_ra_writer_appendf(&w,
            "\"scope_inactive_file_before\":%lld,"
            "\"scope_inactive_file_after\":%lld,"
            "\"scope_active_file_before\":%lld,"
            "\"scope_active_file_after\":%lld,",
            (long long)b->scope_inactive_file_before,
            (long long)b->scope_inactive_file_after,
            (long long)b->scope_active_file_before,
            (long long)b->scope_active_file_after);
        mr_ra_writer_appendf(&w,
            "\"scope_dirty_before\":%lld,"
            "\"scope_dirty_after\":%lld,"
            "\"scope_writeback_before\":%lld,"
            "\"scope_writeback_after\":%lld,",
            (long long)b->scope_dirty_before,
            (long long)b->scope_dirty_after,
            (long long)b->scope_writeback_before,
            (long long)b->scope_writeback_after);
        mr_ra_writer_appendf(&w,
            "\"scope_events_high_before\":%lld,"
            "\"scope_events_high_after\":%lld,"
            "\"scope_events_max_before\":%lld,"
            "\"scope_events_max_after\":%lld,",
            (long long)b->scope_events_high_before,
            (long long)b->scope_events_high_after,
            (long long)b->scope_events_max_before,
            (long long)b->scope_events_max_after);
        mr_ra_writer_appendf(&w,
            "\"scope_events_oom_before\":%lld,"
            "\"scope_events_oom_after\":%lld,"
            "\"scope_events_oom_kill_before\":%lld,"
            "\"scope_events_oom_kill_after\":%lld,",
            (long long)b->scope_events_oom_before,
            (long long)b->scope_events_oom_after,
            (long long)b->scope_events_oom_kill_before,
            (long long)b->scope_events_oom_kill_after);
        mr_ra_writer_appendf(&w,
            "\"scope_refault_file_before\":%lld,"
            "\"scope_refault_file_after\":%lld,"
            "\"scope_refault_delta_pages\":%lld,"
            "\"scope_local_psi_before\":%lld,"
            "\"scope_local_psi_after\":%lld,",
            (long long)b->scope_refault_file_before,
            (long long)b->scope_refault_file_after,
            (long long)b->scope_refault_delta_pages,
            (long long)b->scope_local_psi_before,
            (long long)b->scope_local_psi_after);
        mr_ra_writer_appendf(&w,
            "\"swap_in_pages\":%lld,\"swap_out_pages\":%lld,"
            "\"host_refault_file_pages\":%lld,",
            (long long)b->swap_in_pages, (long long)b->swap_out_pages,
            (long long)b->host_refault_file_pages);
        mr_ra_writer_appendf(&w,
            "\"zram_used_delta_bytes\":%lld,"
            "\"batch_cap_before\":%lld,\"batch_cap_after\":%lld,"
            "\"candidate_score\":%lld,\"no_progress_streak\":%d,",
            (long long)b->zram_used_delta_bytes,
            (long long)b->batch_cap_before, (long long)b->batch_cap_after,
            (long long)b->candidate_score, b->no_progress_streak);
        mr_ra_writer_appendf(&w,
            "\"candidate_reason\":\"%s\",\"stop\":\"%s\"}",
            reason, stop);
    }
    mr_ra_writer_append(&w, "]");
    if (w.overflow) { buf[0] = '\0'; return -1; }
    return 0;
}

int mr_pc_candidates_json(char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_writer_append(&w, "[");
    for (int i = 0; i < pc.candidate_audit_count; i++) {
        const struct mr_pc_candidate_audit *c = &pc.candidate_audit[i];
        char scope[1537], label[769], reason[193];
        mr_ra_json_escape(c->scope_name, scope, sizeof scope);
        mr_ra_json_escape(c->scope_label, label, sizeof label);
        mr_ra_json_escape(c->reason, reason, sizeof reason);
        if (i > 0) mr_ra_writer_append(&w, ",");
        mr_ra_writer_append(&w, "{");
        mr_ra_writer_appendf(&w,
            "\"scope\":\"%s\",\"scope_label\":\"%s\","
            "\"eligible\":%d,\"reason\":\"%s\",\"score\":%lld,",
            scope, label, c->eligible, reason, (long long)c->score);
        mr_ra_writer_appendf(&w,
            "\"inactive_file\":%lld,\"active_file\":%lld,"
            "\"file_bytes\":%lld,\"file_dirty\":%lld,"
            "\"file_writeback\":%lld,",
            (long long)c->inactive_file, (long long)c->active_file,
            (long long)c->file_bytes, (long long)c->file_dirty,
            (long long)c->file_writeback);
        mr_ra_writer_appendf(&w,
            "\"events_high\":%lld,\"events_max\":%lld,"
            "\"events_oom\":%lld,\"events_oom_kill\":%lld,"
            "\"refault_file_pages\":%lld,\"local_psi\":%lld,",
            (long long)c->events_high, (long long)c->events_max,
            (long long)c->events_oom, (long long)c->events_oom_kill,
            (long long)c->refault_file_pages, (long long)c->local_psi);
        mr_ra_writer_appendf(&w,
            "\"refault_before_pages\":%lld,"
            "\"refault_after_pages\":%lld,"
            "\"refault_delta_pages\":%lld,"
            "\"refault_window_ms\":%lld,"
            "\"refault_rate_bytes_per_s\":%lld,"
            "\"refault_ratio_centi\":%lld,",
            (long long)c->refault_before_pages,
            (long long)c->refault_after_pages,
            (long long)c->refault_delta_pages,
            (long long)c->refault_window_ms,
            (long long)c->refault_rate_bytes_per_s,
            (long long)c->refault_ratio_centi);
        mr_ra_writer_appendf(&w,
            "\"phase\":\"%s\","
            "\"inactive_anon\":%lld,"
            "\"active_anon\":%lld,"
            "\"anon_bytes\":%lld,"
            "\"refault_anon_pages\":%lld,"
            "\"refault_anon_before_pages\":%lld,"
            "\"refault_anon_after_pages\":%lld,"
            "\"refault_anon_delta_pages\":%lld,"
            "\"refault_anon_window_ms\":%lld,"
            "\"refault_anon_rate_bytes_per_s\":%lld,"
            "\"refault_anon_ratio_centi\":%lld}",
            c->phase,
            (long long)c->inactive_anon,
            (long long)c->active_anon,
            (long long)c->anon_bytes,
            (long long)c->refault_anon_pages,
            (long long)c->refault_anon_before_pages,
            (long long)c->refault_anon_after_pages,
            (long long)c->refault_anon_delta_pages,
            (long long)c->refault_anon_window_ms,
            (long long)c->refault_anon_rate_bytes_per_s,
            (long long)c->refault_anon_ratio_centi);
    }
    mr_ra_writer_append(&w, "]");
    if (w.overflow) { buf[0] = '\0'; return -1; }
    return 0;
}

int mr_pc_candidates_text(char *buf, size_t cap)
{
    if (buf == NULL || cap == 0) return -1;
    buf[0] = '\0';
    int eligible = 0, refault_high = 0, refault_unknown = 0;
    int telemetry_missing = 0, protected = 0;
    int anon_refault_high = 0, anon_refault_unknown = 0;
    for (int i = 0; i < pc.candidate_audit_count; i++) {
        const struct mr_pc_candidate_audit *c = &pc.candidate_audit[i];
        if (c->eligible) eligible++;
        if (strcmp(c->reason, "refault_high") == 0) refault_high++;
        else if (strcmp(c->reason, "refault_unknown") == 0) refault_unknown++;
        else if (strcmp(c->reason, "telemetry_missing") == 0) telemetry_missing++;
        else if (strcmp(c->reason, "protected") == 0) protected++;
        if (strcmp(c->phase, "anon") == 0) {
            if (strcmp(c->reason, "refault_high") == 0) anon_refault_high++;
            else if (strcmp(c->reason, "refault_unknown") == 0)
                anon_refault_unknown++;
        }
    }
    struct mr_ra_writer w;
    mr_ra_writer_init(&w, buf, cap);
    mr_ra_writer_appendf(&w,
        "count=%d eligible=%d refault_high=%d refault_unknown=%d "
        "telemetry_missing=%d protected=%d "
        "anon_refault_high=%d anon_refault_unknown=%d",
        pc.candidate_audit_count, eligible, refault_high, refault_unknown,
        telemetry_missing, protected, anon_refault_high, anon_refault_unknown);
    int shown = 0;
    for (int i = 0; i < pc.candidate_audit_count && shown < 8; i++) {
        const struct mr_pc_candidate_audit *c = &pc.candidate_audit[i];
        mr_ra_writer_appendf(&w,
            "; %s phase=%s reason=%s refault_delta_pages=%lld "
            "refault_window_ms=%lld refault_anon_before_pages=%lld "
            "refault_anon_after_pages=%lld refault_anon_delta_pages=%lld "
            "refault_anon_window_ms=%lld",
            c->scope_name, c->phase, c->reason,
            (long long)c->refault_delta_pages,
            (long long)c->refault_window_ms,
            (long long)c->refault_anon_before_pages,
            (long long)c->refault_anon_after_pages,
            (long long)c->refault_anon_delta_pages,
            (long long)c->refault_anon_window_ms);
        shown++;
    }
    if (pc.candidate_audit_count > shown)
        mr_ra_writer_append(&w, "; ...");
    if (w.overflow) { buf[0] = '\0'; return -1; }
    return 0;
}

int mr_pc_run_enrolled_v2(const struct mr_pc_config *cfg,
                          const char *const *names, int count,
                          struct mr_pc_result_v2 *out)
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
    return mr_pc_finish_v2(out);
}

int mr_pc_run_enrolled(const struct mr_pc_config *cfg,
                       const char *const *names, int count,
                       struct mr_pc_result *out)
{
    struct mr_pc_result_v2 tmp;
    int rc = mr_pc_run_enrolled_v2(cfg, names, count, &tmp);
    if (out != NULL) *out = tmp.legacy;
    return rc;
}

int mr_pc_run_v2(const struct mr_pc_config *cfg, struct mr_pc_result_v2 *out)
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
    return mr_pc_finish_v2(out);
}

int mr_pc_run(const struct mr_pc_config *cfg, struct mr_pc_result *out)
{
    struct mr_pc_result_v2 tmp;
    int rc = mr_pc_run_v2(cfg, &tmp);
    if (out != NULL) *out = tmp.legacy;
    return rc;
}
