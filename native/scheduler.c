/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 unified smart-reclaim scheduler — implementation. See scheduler.h for
 * the contract. Everything here is user-privileged by default: scope
 * mechanisms write the user's own delegated cgroups via balance_reclaim;
 * global mechanisms are gated behind production gates that answer 0 in a
 * default build; the cooperative mechanism only talks to apps that opted in
 * and passed endpoint identity verification.
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <sys/stat.h>
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "scheduler.h"
#include "balance_reclaim.h"
#include "anon_reclaim.h"
#include "app_coop.h"

/* Production gates of the existing privileged chains, mirrored weakly: the
 * balance bridge defines the real ones; the scheduler declares its own
 * extern so a scheduler-only test build links without the whole bridge. */
extern int mr_production_clean_enabled(void)
    __attribute__((weak));

int mr_sched_gate_scope_mechanisms(void) { return 1; }

int mr_sched_gate_app_coop(void)
{
    return mr_coop_any_app_authorized(NULL, (uint64_t)geteuid(), "/proc");
}

int mr_sched_gate_global_pagecache(void)
{
    if (mr_production_clean_enabled) return mr_production_clean_enabled();
    return 0;
}

int mr_sched_gate_global_slab(void)
{
    /* Deliberately 0: the global drop_caches=2 backend is implemented and
     * tested in the helper, but its policy action and install wiring are not
     * shipped, so no default build may reach it. Flipping this to a real gate
     * is the Owner-approved change (R9 Agent A disposition). */
    (void)0;
    return 0;
}

void mr_sched_config_default(struct mr_sched_config *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->round_budget = 512ull * 1024 * 1024;
    cfg->max_request = 256ull * 1024 * 1024;
    cfg->psi_stop_centi = 3000;   /* 30% absolute machine ceiling */
    cfg->psi_rise_stop_centi = 500;
    cfg->min_accept_percent = 20; /* accept < 20% of asked => low acceptance */
    cfg->slab_fraction_percent = 50;
    cfg->cooldown_ms = 5 * 60 * 1000;
    cfg->slab_enabled = 0; /* R9.1: not a default candidate anymore */
    cfg->coop_enabled = 0; /* R10 Task B: coop release default-off */
    cfg->proc_root = "/proc";
    cfg->sys_root = "/sys";
    cfg->coop_socket_dir = NULL;
    cfg->anon_enabled = 0; /* R12: anonymous reclaim is default-off */
    cfg->anon_swappiness = 200;
    cfg->anon_min_compression_ratio_centi = 120;
    cfg->anon_refault_limit_bytes = 32ull * 1024 * 1024;
    cfg->anon_swap_io_limit_pages_per_s = 20000;
    cfg->anon_min_scope_bytes = 16ull * 1024 * 1024;
    cfg->anon_fraction_percent = 50;
    cfg->anon_disk_swap_activity_limit_pages_per_s = 2000;
    cfg->anon_preflight_window_ms = 200;
    cfg->anon_medium_risk_budget_percent = 50;
}

static uint64_t pct(uint64_t v, uint32_t percent)
{
    return v * (uint64_t)percent / 100u;
}

int mr_sched_read_scope(const char *cgroup_dir, struct mr_sched_scope *out)
{
    char path[PATH_MAX];
    if (!cgroup_dir || !out) return -1;
    memset(out, 0, sizeof(*out));
    const char *slash = strrchr(cgroup_dir, '/');
    const char *name = slash ? slash + 1 : cgroup_dir;
    if (!name[0] || strlen(name) >= sizeof(out->name)) return -1;
    snprintf(out->name, sizeof(out->name), "%s", name);
    int wrote = snprintf(path, sizeof(path), "%s/memory.stat", cgroup_dir);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return -1;
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    char line[256];
    int found = 0;
    while (fgets(line, sizeof(line), f)) {
        char key[64];
        long long v;
        if (sscanf(line, "%63s %lld", key, &v) != 2) continue;
        if (!strcmp(key, "file")) { out->file_bytes = v; found = 1; }
        else if (!strcmp(key, "active_file")) out->active_file = v;
        else if (!strcmp(key, "inactive_file")) out->inactive_file = v;
        else if (!strcmp(key, "slab_reclaimable")) out->slab_reclaimable = v;
        else if (!strcmp(key, "anon")) out->anon_bytes = v;
        else if (!strcmp(key, "inactive_anon")) out->inactive_anon = v;
    }
    fclose(f);
    return found ? 0 : -1;
}

static int scope_name_cmp(const void *a, const void *b)
{
    const struct mr_sched_scope *sa = a;
    const struct mr_sched_scope *sb = b;
    return strcmp(sa->name, sb->name);
}

int mr_sched_scopes(const char *sys_root, uint64_t user_uid,
                    struct mr_sched_scope *out, int max)
{
    char base[PATH_MAX];
    if (!out || max <= 0) return 0;
    const char *root = (sys_root && sys_root[0]) ? sys_root : "/sys";
    int wrote = snprintf(base, sizeof(base),
                         "%s/fs/cgroup/user.slice/user-%llu.slice/user@%llu.service/app.slice",
                         root, (unsigned long long)user_uid,
                         (unsigned long long)user_uid);
    if (wrote < 0 || (size_t)wrote >= sizeof(base)) return 0;
    DIR *d = opendir(base);
    if (!d) return 0;
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) != NULL && n < max) {
        if (e->d_name[0] == '.') continue;
        size_t len = strlen(e->d_name);
        /* Leaf app scopes only: .slice entries are parents and would double
         * count their children if treated as candidates. */
        if (len <= 6 || strcmp(e->d_name + len - 6, ".scope") != 0) continue;
        if (len >= sizeof(out[n].name)) continue;
        char path[PATH_MAX];
        wrote = snprintf(path, sizeof(path), "%s/%s", base, e->d_name);
        if (wrote < 0 || (size_t)wrote >= sizeof(path)) continue;
        if (mr_sched_read_scope(path, &out[n]) == 0) {
            memcpy(out[n].name, e->d_name, len + 1);
            out[n].cooldown_until_ms = 0;
            n++;
        }
    }
    closedir(d);
    if (n > 1) qsort(out, (size_t)n, sizeof(out[0]), scope_name_cmp);
    return n;
}

/* --- file-first: the R8 engine's semantics, unchanged --------------------- */
int64_t mr_sched_estimate_scope_file_first(const struct mr_sched_scope *s,
                                           const struct mr_sched_config *cfg)
{
    (void)cfg;
    if (!s || s->inactive_file <= 0) return 0;
    /* the engine's active-workset guard: near-active scopes are left alone */
    if (s->active_file > 0 && s->inactive_file < s->active_file / 8) return 0;
    return s->inactive_file;
}

/* R12: anonymous reclaim estimate. Only offered when the caller explicitly
 * enabled it; the cap is a fraction of the scope's resident anonymous memory
 * (the kernel's LRU still decides which pages are cold). */
int64_t mr_sched_estimate_scope_anon(const struct mr_sched_scope *s,
                                     const struct mr_sched_config *cfg)
{
    if (!s || !cfg || !cfg->anon_enabled) return 0;
    uint64_t floor = cfg->anon_min_scope_bytes
                         ? cfg->anon_min_scope_bytes
                         : 16ull * 1024 * 1024;
    if (s->anon_bytes < (int64_t)floor) return 0;
    uint32_t fraction = cfg->anon_fraction_percent
                            ? cfg->anon_fraction_percent
                            : 50u;
    if (fraction > 100u) fraction = 100u;
    return s->anon_bytes * (int64_t)fraction / 100;
}

/* --- scope slab: same write channel, estimate adds the scope's -------------
 * slab_reclaimable with a conservative haircut. The kernel reclaims cache
 * AND reclaimable slab for the cgroup on memory.reclaim, so this estimate is
 * backed by real kernel semantics — not a new permission surface. */
int64_t mr_sched_estimate_scope_slab(const struct mr_sched_scope *s,
                                     const struct mr_sched_config *cfg)
{
    if (!s) return 0;
    /* the active-workset guard applies to the WHOLE scope: slab of a busy
     * application is its hot dentry/inode cache too, so a near-active scope
     * is left alone in full (same policy line as file-first). */
    if (s->inactive_file <= 0 && s->slab_reclaimable <= 0) return 0;
    if (s->active_file > 0 && s->inactive_file < s->active_file / 8)
        return 0;
    uint64_t file = (uint64_t)(s->inactive_file > 0 ? s->inactive_file : 0);
    uint64_t slab = 0;
    if (s->slab_reclaimable > 0 && cfg && cfg->slab_fraction_percent)
        slab = pct((uint64_t)s->slab_reclaimable, cfg->slab_fraction_percent);
    return (int64_t)(file + slab);
}

/* shared executor for both scope mechanisms: open the scope dir, delegate to
 * balance_reclaim's real runner (the R8 write seam, probe, PSI guards). */
static int64_t scope_execute(const struct mr_sched_scope *s,
                             const struct mr_sched_config *cfg,
                             int64_t request_bytes, int64_t *out_accepted,
                             const char *sys_root, uint64_t user_uid)
{
    (void)cfg;
    if (out_accepted) *out_accepted = 0;
    if (!s || !s->name[0] || !mr_coop_scope_name_valid(s->name) ||
        request_bytes <= 0 || !sys_root)
        return -1;
    char path[PATH_MAX];
    int wrote = snprintf(path, sizeof(path),
                         "%s/fs/cgroup/user.slice/user-%llu.slice/user@%llu.service/app.slice/%s",
                         sys_root, (unsigned long long)user_uid,
                         (unsigned long long)user_uid, s->name);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return -1;
    int dirfd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dirfd < 0) return -1;
    struct mr_bal_run_config rc;
    mr_bal_run_config_for_budget((uint64_t)request_bytes, &rc);
    rc.batch_bytes = (uint64_t)request_bytes > 64ull * 1024 * 1024
                         ? 64ull * 1024 * 1024
                         : (uint64_t)request_bytes;
    struct mr_bal_run_result res;
    memset(&res, 0, sizeof(res));
    int rc_int = mr_bal_reclaim_run(dirfd, &rc, &res);
    close(dirfd);
    if (out_accepted) *out_accepted = res.accepted_bytes;
    if (res.accepted_bytes == 0 &&
        (rc_int != 0 || res.status == MR_BAL_RUN_UNSUPPORTED ||
         res.status == MR_BAL_RUN_NO_SCOPE ||
         res.status == MR_BAL_RUN_BAD_REQUEST ||
         res.status == MR_BAL_RUN_STOPPED)) {
        /* refused before anything was accepted: report failure, not a
         * successful zero-byte round */
        return -1;
    }
    return res.accepted_bytes;
}

int64_t mr_sched_execute_scope_file_first(const struct mr_sched_scope *s,
                                          const struct mr_sched_config *cfg,
                                          int64_t request_bytes,
                                          int64_t *out_accepted)
{
    return scope_execute(s, cfg, request_bytes, out_accepted,
                         cfg ? cfg->sys_root : "/sys",
                         /* uid is supplied by the evidence in round(); the
                          * direct-call path uses the real euid */
                         (uint64_t)geteuid());
}

int64_t mr_sched_execute_scope_slab(const struct mr_sched_scope *s,
                                    const struct mr_sched_config *cfg,
                                    int64_t request_bytes,
                                    int64_t *out_accepted)
{
    /* identical kernel channel; a distinct mechanism id so budgets and
     * estimates are attributable apart */
    return scope_execute(s, cfg, request_bytes, out_accepted,
                         cfg ? cfg->sys_root : "/sys",
                         (uint64_t)geteuid());
}

/* R12/R13: anonymous reclaim. Separate channel and separate guards from the
 * file-first engine; only runs when cfg->anon_enabled is set. R13 adds the
 * preflight swap-backend risk check and separates the observed deltas. */
int64_t mr_sched_execute_scope_anon_ex2(const struct mr_sched_scope *s,
                                        const struct mr_sched_config *cfg,
                                        int64_t request_bytes,
                                        int64_t *out_accepted,
                                        struct mr_sched_anon_report *out_report)
{
    if (out_accepted) *out_accepted = 0;
    if (out_report) memset(out_report, 0, sizeof *out_report);
    if (!s || !s->name[0] || !mr_anon_scope_name_valid(s->name) ||
        request_bytes <= 0 || !cfg || !cfg->anon_enabled)
        return -1;
    const char *sys_root = (cfg->sys_root && cfg->sys_root[0]) ? cfg->sys_root
                                                               : "/sys";
    const char *proc_root = (cfg->proc_root && cfg->proc_root[0])
                                ? cfg->proc_root
                                : "/proc";
    char path[PATH_MAX];
    int wrote = snprintf(path, sizeof(path),
                         "%s/fs/cgroup/user.slice/user-%llu.slice/user@%llu.service/app.slice/%s",
                         sys_root, (unsigned long long)geteuid(),
                         (unsigned long long)geteuid(), s->name);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return -1;
    if (!mr_anon_scope_path_valid(path, (unsigned long)geteuid())) return -1;
    int dirfd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dirfd < 0) return -1;
    char zram_path[PATH_MAX], disksize_path[PATH_MAX], meminfo_path[PATH_MAX];
    char psi_path[PATH_MAX], vmstat_path[PATH_MAX], swaps_path[PATH_MAX];
    snprintf(zram_path, sizeof(zram_path), "%s/block/zram0/mm_stat", sys_root);
    snprintf(disksize_path, sizeof(disksize_path), "%s/block/zram0/disksize",
             sys_root);
    snprintf(meminfo_path, sizeof(meminfo_path), "%s/meminfo", proc_root);
    snprintf(psi_path, sizeof(psi_path), "%s/pressure/memory", proc_root);
    snprintf(vmstat_path, sizeof(vmstat_path), "%s/vmstat", proc_root);
    snprintf(swaps_path, sizeof(swaps_path), "%s/swaps", proc_root);
    struct mr_anon_config ac;
    mr_anon_config_default(&ac);
    ac.budget_bytes = (uint64_t)request_bytes;
    ac.swappiness = cfg->anon_swappiness;
    ac.psi_stop_centi = cfg->psi_stop_centi;
    ac.psi_rise_stop_centi = cfg->psi_rise_stop_centi;
    ac.min_compression_ratio_centi = cfg->anon_min_compression_ratio_centi;
    ac.refault_limit_bytes = cfg->anon_refault_limit_bytes;
    ac.swap_io_limit_pages_per_s = cfg->anon_swap_io_limit_pages_per_s;
    ac.min_scope_anon_bytes = cfg->anon_min_scope_bytes;
    ac.anon_fraction_percent = cfg->anon_fraction_percent;
    ac.disk_swap_activity_limit_pages_per_s =
        cfg->anon_disk_swap_activity_limit_pages_per_s;
    ac.preflight_window_ms = cfg->anon_preflight_window_ms;
    ac.medium_risk_budget_percent = cfg->anon_medium_risk_budget_percent;
    ac.zram_mm_stat_path = zram_path;
    ac.zram_disksize_path = disksize_path;
    ac.meminfo_path = meminfo_path;
    ac.psi_path = psi_path;
    ac.vmstat_path = vmstat_path;
    ac.swaps_path = swaps_path;
    struct mr_anon_result ar;
    int rc = mr_anon_reclaim_run(dirfd, &ac, &ar);
    close(dirfd);
    if (out_accepted) *out_accepted = (int64_t)ar.accepted_bytes;
    if (out_report) {
        out_report->anon_stop = ar.stop;
        out_report->backend_observed = ar.backend_observed;
        out_report->backend_risk = ar.backend_risk;
        out_report->zram_only_observed = ar.zram_only_observed;
        out_report->scope_anon_drop_bytes = ar.scope_anon_drop_bytes;
        out_report->mem_available_delta_bytes = ar.mem_available_delta_bytes;
        out_report->zram_used_delta_bytes = ar.zram_used_delta_bytes;
        out_report->disk_swap_used_delta_bytes =
            ar.disk_swap_used_delta_bytes;
        out_report->scope_swap_current_delta_bytes =
            ar.scope_swap_current_delta_bytes;
    }
    if (rc != 0 || ar.accepted_bytes == 0) return -1;
    return (int64_t)ar.accepted_bytes;
}

int64_t mr_sched_execute_scope_anon_ex(const struct mr_sched_scope *s,
                                       const struct mr_sched_config *cfg,
                                       int64_t request_bytes,
                                       int64_t *out_accepted,
                                       int64_t *out_anon_stop)
{
    struct mr_sched_anon_report report;
    int64_t r = mr_sched_execute_scope_anon_ex2(s, cfg, request_bytes,
                                                out_accepted, &report);
    if (out_anon_stop) *out_anon_stop = report.anon_stop;
    return r;
}

int64_t mr_sched_execute_scope_anon(const struct mr_sched_scope *s,
                                    const struct mr_sched_config *cfg,
                                    int64_t request_bytes,
                                    int64_t *out_accepted)
{
    return mr_sched_execute_scope_anon_ex(s, cfg, request_bytes, out_accepted,
                                          NULL);
}

/* --- cooperative: only verified apps that opted in ----------------------- */
int64_t mr_sched_execute_app_coop(const struct mr_sched_scope *s,
                                  const struct mr_sched_config *cfg,
                                  uint64_t expected_uid,
                                  int64_t request_bytes,
                                  int64_t *out_accepted)
{
    (void)request_bytes;
    if (out_accepted) *out_accepted = 0;
    if (!s || !s->name[0] || !cfg) return -1;
    /* Defense in depth (R10 Task B): even a direct call must not TRIM when
     * the operator never enabled the cooperative channel (default-off). */
    if (!cfg->coop_enabled) return -1;
    const char *proc_root = cfg->proc_root ? cfg->proc_root : "/proc";
    enum mr_coop_outcome oc = MR_COOP_UNREACHABLE;
    int64_t returned = mr_coop_request_trim_verified(
        s->name, cfg->coop_socket_dir, expected_uid, proc_root, 2000, &oc);
    if (returned < 0) return -1;
    if (oc == MR_COOP_REFUSED || oc == MR_COOP_UNREACHABLE ||
        oc == MR_COOP_UNVERIFIED || oc == MR_COOP_MALFORMED ||
        oc == MR_COOP_WENT_TO_SWAP) {
        return -1; /* swap is not physical; never count it */
    }
    if (out_accepted) *out_accepted = returned > 0 ? returned : 0;
    return returned;
}

/* --- real post-operation machine samples ---------------------------------- */
static int64_t read_mem_available_bytes(const char *proc_root)
{
    const char *root = (proc_root && proc_root[0]) ? proc_root : "/proc";
    char path[PATH_MAX];
    int wrote = snprintf(path, sizeof(path), "%s/meminfo", root);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return -1;
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    char line[256];
    int64_t result = -1;
    while (fgets(line, sizeof(line), f)) {
        long long kib = 0;
        if (sscanf(line, "MemAvailable: %lld", &kib) == 1 && kib >= 0) {
            if (kib <= INT64_MAX / 1024) result = (int64_t)kib * 1024;
            break;
        }
    }
    fclose(f);
    return result;
}

static int read_psi_some_centi(const char *proc_root, uint32_t *out)
{
    if (!out) return -1;
    const char *root = (proc_root && proc_root[0]) ? proc_root : "/proc";
    char path[PATH_MAX];
    int wrote = snprintf(path, sizeof(path), "%s/pressure/memory", root);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return -1;
    FILE *f = fopen(path, "re");
    if (!f) return -1;
    char line[512];
    int got = -1;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "some ", 5) != 0) continue;
        char *p = line + 5;
        while (*p) {
            while (*p == ' ' || *p == '\t') p++;
            if (strncmp(p, "avg10=", 6) == 0) {
                char *end = NULL;
                double v = strtod(p + 6, &end);
                if (end != p + 6 && v >= 0.0 && v <= 100.0) {
                    long long c = (long long)(v * 100.0 + 0.5);
                    if (c >= 0 && c <= (long long)UINT32_MAX) {
                        *out = (uint32_t)c;
                        got = 0;
                    }
                }
                break;
            }
            while (*p && *p != ' ' && *p != '\t' && *p != '\n') p++;
        }
        break;
    }
    fclose(f);
    return got;
}

/* Returns 1 when real post-op pressure crossed a configured guard, 0 when
 * calm or unmeasurable (valid=0 is reported; nothing is fabricated). */
static int sample_after(const struct mr_sched_config *cfg,
                        struct mr_sched_result *out)
{
    int64_t mem = read_mem_available_bytes(cfg->proc_root);
    if (mem >= 0) {
        out->mem_available_after = mem;
        out->mem_available_after_valid = 1;
    } else {
        out->mem_available_after = -1;
        out->mem_available_after_valid = 0;
    }
    uint32_t psi = 0;
    if (read_psi_some_centi(cfg->proc_root, &psi) == 0) {
        out->psi_after_centi = psi;
        out->psi_after_valid = 1;
    } else {
        out->psi_after_centi = 0;
        out->psi_after_valid = 0;
    }
    if (!out->psi_after_valid) return 0;
    int worse = 0;
    if (cfg->psi_stop_centi > 0 &&
        out->psi_after_centi >= cfg->psi_stop_centi)
        worse = 1;
    if (cfg->psi_rise_stop_centi > 0 &&
        (uint64_t)out->psi_after_centi >=
            (uint64_t)out->psi_before_centi +
                (uint64_t)cfg->psi_rise_stop_centi)
        worse = 1;
    return worse;
}

/* --- cross-round cooldown state ------------------------------------------- */
void mr_sched_state_init(struct mr_sched_state *state)
{
    if (state) memset(state, 0, sizeof(*state));
}

static uint64_t state_cooldown(const struct mr_sched_state *state,
                               uint64_t uid, const char *scope)
{
    if (!state || !scope) return 0;
    int n = state->count;
    if (n > MR_SCHED_STATE_MAX) n = MR_SCHED_STATE_MAX;
    for (int i = 0; i < n; i++) {
        if (state->entries[i].user_uid == uid &&
            !strcmp(state->entries[i].scope, scope))
            return state->entries[i].cooldown_until_ms;
    }
    return 0;
}

static void state_set_cooldown(struct mr_sched_state *state, uint64_t uid,
                               const char *scope, uint64_t until_ms)
{
    if (!state || !scope || !scope[0]) return;
    int n = state->count;
    if (n > MR_SCHED_STATE_MAX) n = MR_SCHED_STATE_MAX;
    int free_idx = -1;
    int oldest = -1;
    uint64_t oldest_until = UINT64_MAX;
    for (int i = 0; i < n; i++) {
        if (state->entries[i].scope[0] == '\0' &&
            state->entries[i].user_uid == 0 && free_idx < 0)
            free_idx = i;
        if (state->entries[i].user_uid == uid &&
            !strcmp(state->entries[i].scope, scope)) {
            state->entries[i].cooldown_until_ms = until_ms;
            return;
        }
        if (state->entries[i].cooldown_until_ms < oldest_until) {
            oldest_until = state->entries[i].cooldown_until_ms;
            oldest = i;
        }
    }
    int idx;
    if (free_idx >= 0) idx = free_idx;
    else if (n < MR_SCHED_STATE_MAX) idx = n;
    else idx = oldest;
    if (idx < 0) return;
    if (idx == n && state->count < MR_SCHED_STATE_MAX)
        state->count = n + 1;
    state->entries[idx].user_uid = uid;
    snprintf(state->entries[idx].scope, sizeof(state->entries[idx].scope),
             "%s", scope);
    state->entries[idx].cooldown_until_ms = until_ms;
}

static uint64_t cooldown_deadline(uint64_t now, uint64_t cooldown_ms)
{
    if (cooldown_ms == 0) return 0;
    if (now > UINT64_MAX - cooldown_ms) return UINT64_MAX;
    return now + cooldown_ms;
}

/* --- the round ----------------------------------------------------------- */
void mr_sched_round_with_state(const struct mr_sched_config *cfg,
                               const struct mr_sched_evidence *ev,
                               struct mr_sched_state *state,
                               struct mr_sched_result *out)
{
    struct mr_sched_config local;
    if (!cfg) { mr_sched_config_default(&local); cfg = &local; }
    if (!out) return;
    memset(out, 0, sizeof(*out));
    out->mem_available_after = -1;
    if (!ev) { out->status = 3; out->stop = MR_SCHED_STOP_NO_MECHANISM; return; }

    out->mem_available_before = (int64_t)ev->mem_available;
    out->psi_before_centi = ev->psi_some_centi;

    if (cfg->psi_stop_centi > 0 && ev->psi_some_centi >= cfg->psi_stop_centi) {
        out->status = 3; /* refuse outright: the machine is under real pressure */
        out->stop = MR_SCHED_STOP_PRESSURE_WORSE;
        return;
    }

    /* enumerate candidates once; every mechanism estimates against the SAME
     * snapshot so attribution cannot drift between mechanisms */
    struct mr_sched_scope scopes[64];
    memset(scopes, 0, sizeof(scopes));
    int n = mr_sched_scopes(cfg->sys_root, ev->user_uid, scopes, 64);
    if (n <= 0) {
        out->status = 2;
        out->stop = MR_SCHED_STOP_NO_CANDIDATE;
        return;
    }

    /* load persisted cooldowns into this round's scope snapshot */
    for (int i = 0; i < n; i++)
        scopes[i].cooldown_until_ms =
            state_cooldown(state, ev->user_uid, scopes[i].name);

    /* pick the (mechanism, scope) with the largest estimate that passes its
     * gate, its cooldown, and has not been consumed this round */
    int64_t best_estimate = 0;
    int best_mech = MR_SCHED_NONE;
    int best_idx = -1;
    int any_gate_open = 0;
    int any_not_cooling = 0;
    for (int i = 0; i < n; i++) {
        if (scopes[i].cooldown_until_ms > ev->now_ms) continue;
        any_not_cooling = 1;
        struct { int id; int gate; int64_t (*est)(const struct mr_sched_scope *,
                                                  const struct mr_sched_config *); } cand[] = {
            { MR_SCHED_SCOPE_FILE_FIRST, mr_sched_gate_scope_mechanisms(),
              mr_sched_estimate_scope_file_first },
            /* R9.1 Task A verdict: the slab estimate was not backed by
             * attributable reclaim on the real machine (the channel answers
             * EAGAIN on young cache; the rest is the kernel's own work), so
             * this mechanism is opt-in only */
            { MR_SCHED_SCOPE_SLAB,
              mr_sched_gate_scope_mechanisms() && cfg->slab_enabled,
              mr_sched_estimate_scope_slab },
            /* R12: anonymous reclaim to ZRAM/swap; default-off, explicit
             * opt-in only. Never selected by the automatic rules whitelist. */
            { MR_SCHED_SCOPE_ANON,
              mr_sched_gate_scope_mechanisms() && cfg->anon_enabled,
              mr_sched_estimate_scope_anon },
        };
        for (size_t m = 0; m < sizeof(cand) / sizeof(cand[0]); m++) {
            if (!cand[m].gate) continue;
            any_gate_open = 1;
            int64_t e = cand[m].est(&scopes[i], cfg);
            if (e > best_estimate) {
                best_estimate = e;
                best_mech = cand[m].id;
                best_idx = i;
            }
        }
    }

    /* cooperative: explicitly select ONE enumerated scope that has a
     * verified, authorized endpoint. No NULL target and no expansion to
     * sockets belonging to other applications/scopes.
     * R10 Task B: the whole cooperative channel is default-off. Probing
     * other processes' sockets is an outward side effect the scheduler
     * must never perform unless the operator enabled coop_enabled. */
    if (best_idx < 0 && any_not_cooling && cfg->coop_enabled) {
        for (int i = 0; i < n; i++) {
            if (scopes[i].cooldown_until_ms > ev->now_ms) continue;
            if (!mr_coop_scope_name_valid(scopes[i].name)) continue;
            enum mr_coop_state st = mr_coop_probe_scope(
                scopes[i].name, cfg->coop_socket_dir, ev->user_uid,
                cfg->proc_root);
            if (st == MR_COOP_STATE_AUTHORIZED) {
                best_idx = i;
                best_mech = MR_SCHED_APP_COOP;
                break;
            }
        }
    }

    if (best_mech == MR_SCHED_NONE) {
        out->status = 2;
        if (!any_not_cooling)
            out->stop = MR_SCHED_STOP_COOLDOWN;
        else
            out->stop = any_gate_open ? MR_SCHED_STOP_NO_CANDIDATE
                                      : MR_SCHED_STOP_NO_MECHANISM;
        return;
    }

    out->mechanism = best_mech;
    snprintf(out->scope, sizeof(out->scope), "%s", scopes[best_idx].name);

    if (best_mech == MR_SCHED_APP_COOP) {
        int64_t accepted = 0;
        int64_t r = mr_sched_execute_app_coop(&scopes[best_idx], cfg,
                                              ev->user_uid, 0, &accepted);
        if (r < 0) {
            out->status = 2;
            out->stop = MR_SCHED_STOP_APP_UNSUPPORTED;
            out->accepted_bytes = 0;
            out->app_returned_bytes = 0;
            return;
        }
        out->app_returned_bytes = r;
        out->accepted_bytes = 0; /* app-reported bytes are NOT kernel accepted */
        if (cfg->cooldown_ms > 0)
            state_set_cooldown(state, ev->user_uid, scopes[best_idx].name,
                               cooldown_deadline(ev->now_ms, cfg->cooldown_ms));
        if (sample_after(cfg, out)) {
            out->status = 1;
            out->stop = MR_SCHED_STOP_PRESSURE_WORSE;
            return;
        }
        out->status = 0;
        out->stop = MR_SCHED_STOP_NONE;
        return;
    }

    uint64_t budget = cfg->round_budget;
    if (budget > cfg->max_request) budget = cfg->max_request;
    int64_t requested = best_estimate;
    if ((uint64_t)requested > budget) requested = (int64_t)budget;
    out->requested_bytes = requested;
    int64_t accepted = 0;
    int64_t r;
    if (best_mech == MR_SCHED_SCOPE_FILE_FIRST)
        r = mr_sched_execute_scope_file_first(&scopes[best_idx], cfg,
                                              requested, &accepted);
    else if (best_mech == MR_SCHED_SCOPE_ANON) {
        struct mr_sched_anon_report report;
        r = mr_sched_execute_scope_anon_ex2(&scopes[best_idx], cfg, requested,
                                            &accepted, &report);
        out->anon_stop = report.anon_stop;
        out->anon_backend = report.backend_observed;
        out->anon_backend_risk = report.backend_risk;
        out->anon_zram_only_observed = report.zram_only_observed;
        out->anon_scope_anon_drop_bytes = report.scope_anon_drop_bytes;
        out->anon_mem_available_delta_bytes =
            report.mem_available_delta_bytes;
        out->anon_zram_used_delta_bytes = report.zram_used_delta_bytes;
        out->anon_disk_swap_used_delta_bytes =
            report.disk_swap_used_delta_bytes;
        out->anon_scope_swap_current_delta_bytes =
            report.scope_swap_current_delta_bytes;
    } else
        r = mr_sched_execute_scope_slab(&scopes[best_idx], cfg,
                                        requested, &accepted);
    if (r < 0 && accepted <= 0) {
        out->status = 2;
        out->stop = best_mech == MR_SCHED_SCOPE_ANON
                        ? MR_SCHED_STOP_ANON_GUARD
                        : MR_SCHED_STOP_NO_CANDIDATE;
        out->accepted_bytes = 0;
        return;
    }
    out->accepted_bytes = accepted;
    if (cfg->cooldown_ms > 0 && r >= 0)
        state_set_cooldown(state, ev->user_uid, scopes[best_idx].name,
                           cooldown_deadline(ev->now_ms, cfg->cooldown_ms));

    /* Real post-operation PSI sample: no copied/fabricated after-values. */
    if (sample_after(cfg, out)) {
        out->status = 1;
        out->stop = MR_SCHED_STOP_PRESSURE_WORSE;
        return;
    }

    /* request-acceptance stop: accepted/requested — NOT physical reclaim */
    if (cfg->min_accept_percent > 0 && requested > 0 &&
        (uint64_t)accepted < pct((uint64_t)requested, cfg->min_accept_percent)) {
        out->status = 1;
        out->stop = MR_SCHED_STOP_LOW_ACCEPT;
        return;
    }

    out->status = (r < 0 && accepted > 0) ? 1 : 0;
    out->stop = MR_SCHED_STOP_NONE;
}

static struct mr_sched_state fallback_state;
static pthread_mutex_t fallback_lock = PTHREAD_MUTEX_INITIALIZER;

void mr_sched_round(const struct mr_sched_config *cfg,
                    const struct mr_sched_evidence *ev,
                    struct mr_sched_result *out)
{
    pthread_mutex_lock(&fallback_lock);
    mr_sched_round_with_state(cfg, ev, &fallback_state, out);
    pthread_mutex_unlock(&fallback_lock);
}

const char *mr_sched_stop_text(int64_t stop, int zh)
{
    switch (stop) {
    case MR_SCHED_STOP_NONE:
        return zh ? "无停止原因" : "no stop";
    case MR_SCHED_STOP_NO_MECHANISM:
        return zh ? "没有可用的回收机制（全部被门禁关闭）"
                  : "no reclaim mechanism is enabled";
    case MR_SCHED_STOP_NO_CANDIDATE:
        return zh ? "没有找到可安全回收的候选（活跃应用被保护）"
                  : "no safe candidate (active apps are protected)";
    case MR_SCHED_STOP_BUDGET:
        return zh ? "本轮预算已用尽" : "round budget spent";
    case MR_SCHED_STOP_LOW_ACCEPT:
        return zh
            ? "请求接受率低于下限（accepted/requested 是请求接受率，不是物理回收收益）"
            : "request acceptance below floor (accepted/requested is request acceptance, not physical reclaim)";
    case MR_SCHED_STOP_PRESSURE_WORSE:
        return zh ? "系统压力过高或操作后恶化，已拒绝或停止"
                  : "machine pressure too high or worsened after the operation; refused or stopped";
    case MR_SCHED_STOP_COOLDOWN:
        return zh ? "该应用刚清理过，处于冷却期" : "target is cooling down";
    case MR_SCHED_STOP_ANON_GUARD:
        return zh ? "匿名页回收被守卫拒绝（ZRAM 空间、PSI、refault 或 swap I/O）"
                  : "anonymous reclaim refused by its guard (ZRAM room, PSI, refault or swap I/O)";
    case MR_SCHED_STOP_APP_UNSUPPORTED:
        return zh ? "该应用没有提供可验证的官方协作释放接口（未伪造支持）"
                  : "app exposes no verified official cooperative-release interface";
    default:
        return zh ? "未知原因" : "unknown reason";
    }
}
