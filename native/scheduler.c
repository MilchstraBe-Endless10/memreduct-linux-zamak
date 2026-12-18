/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 unified smart-reclaim scheduler — implementation. See scheduler.h for
 * the contract. Everything here is user-privileged by default: scope
 * mechanisms write the user's own delegated cgroups via balance_reclaim;
 * global mechanisms are gated behind production gates that answer 0 in a
 * default build; the cooperative mechanism only talks to apps that opted in
 * by listening on their own socket.
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <sys/stat.h>
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "scheduler.h"
#include "balance_reclaim.h"
#include "app_coop.h"

/* Production gates of the existing privileged chains, mirrored weakly: the
 * balance bridge defines the real ones; the scheduler declares its own
 * extern so a scheduler-only test build links without the whole bridge. */
extern int mr_production_clean_enabled(void)
    __attribute__((weak));

int mr_sched_gate_scope_mechanisms(void) { return 1; }

int mr_sched_gate_app_coop(void)
{
    return mr_coop_any_app_listening();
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
    cfg->min_yield_percent = 20;  /* accept < 20% of asked => low yield */
    cfg->slab_fraction_percent = 50;
    cfg->cooldown_ms = 5 * 60 * 1000;
    cfg->slab_enabled = 0; /* R9.1: not a default candidate anymore */
    cfg->proc_root = "/proc";
    cfg->sys_root = "/sys";
    cfg->coop_socket_dir = NULL;
}

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static uint64_t pct(uint64_t v, uint32_t percent)
{
    return v * (uint64_t)percent / 100u;
}

int mr_sched_read_scope(const char *cgroup_dir, struct mr_sched_scope *out)
{
    char path[PATH_MAX];
    if (!cgroup_dir || !out) return -1;
    snprintf(out->name, sizeof(out->name), "%s",
             strrchr(cgroup_dir, '/') ? strrchr(cgroup_dir, '/') + 1 : cgroup_dir);
    snprintf(path, sizeof(path), "%s/memory.stat", cgroup_dir);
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
    }
    fclose(f);
    return found ? 0 : -1;
}

int mr_sched_scopes(const char *sys_root, uint64_t user_uid,
                    struct mr_sched_scope *out, int max)
{
    char base[PATH_MAX];
    snprintf(base, sizeof(base),
             "%s/fs/cgroup/user.slice/user-%llu.slice/user@%llu.service/app.slice",
             sys_root, (unsigned long long)user_uid,
             (unsigned long long)user_uid);
    DIR *d = opendir(base);
    if (!d) return 0;
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) != NULL && n < max) {
        if (e->d_name[0] == '.') continue;
        char path[PATH_MAX];
        snprintf(path, sizeof(path), "%s/%s", base, e->d_name);
        if (mr_sched_read_scope(path, &out[n]) == 0) {
            snprintf(out[n].name, sizeof(out[n].name), "%s", e->d_name);
            n++;
        }
    }
    closedir(d);
    return n;
}

/* --- file-first: the R8 engine's semantics, unchanged --------------------- */
int64_t mr_sched_estimate_scope_file_first(const struct mr_sched_scope *s,
                                           const struct mr_sched_config *cfg)
{
    (void)cfg;
    if (!s || s->inactive_file <= 0) return 0;
    /* the engine's active-workset guard: near-active scopes are left alone */
    if (s->active_file > 0 && s->inactive_file < s->active_file / 8ull) return 0;
    return s->inactive_file;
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
    if (s->active_file > 0 && s->inactive_file < s->active_file / 8ull)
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
    char path[PATH_MAX];
    snprintf(path, sizeof(path),
             "%s/fs/cgroup/user.slice/user-%llu.slice/user@%llu.service/app.slice/%s",
             sys_root, (unsigned long long)user_uid,
             (unsigned long long)user_uid, s->name);
    int dirfd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dirfd < 0) return -1;
    struct mr_bal_run_config rc;
    mr_bal_run_config_for_budget((uint64_t)request_bytes, &rc);
    rc.batch_bytes = (uint64_t)request_bytes > 64ull * 1024 * 1024
                         ? 64ull * 1024 * 1024
                         : (uint64_t)request_bytes;
    struct mr_bal_run_result res;
    int rc_int = mr_bal_reclaim_run(dirfd, &rc, &res);
    close(dirfd);
    if (out_accepted) *out_accepted = res.accepted_bytes;
    if (rc_int != 0 && res.accepted_bytes == 0) {
        /* refused before anything was accepted */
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

/* --- cooperative: only apps that opted in -------------------------------- */
int64_t mr_sched_execute_app_coop(const struct mr_sched_scope *s,
                                  const struct mr_sched_config *cfg,
                                  int64_t request_bytes,
                                  int64_t *out_accepted)
{
    (void)request_bytes;
    int64_t returned = mr_coop_request_trim(s->name, cfg ? cfg->coop_socket_dir
                                                         : NULL);
    if (out_accepted) *out_accepted = returned > 0 ? returned : 0;
    return returned;
}

/* --- the round ----------------------------------------------------------- */
void mr_sched_round(const struct mr_sched_config *cfg,
                    const struct mr_sched_evidence *ev,
                    struct mr_sched_result *out)
{
    struct mr_sched_config local;
    if (!cfg) { mr_sched_config_default(&local); cfg = &local; }
    if (!out) return;
    memset(out, 0, sizeof(*out));
    if (!ev) { out->status = 3; out->stop = MR_SCHED_STOP_NO_MECHANISM; return; }

    out->mem_available_before = (int64_t)ev->mem_available;
    out->psi_before_centi = ev->psi_some_centi;

    if (ev->psi_some_centi >= cfg->psi_stop_centi) {
        out->status = 3; /* refuse outright: the machine is under real pressure */
        out->stop = MR_SCHED_STOP_PRESSURE_WORSE;
        return;
    }

    /* enumerate candidates once; every mechanism estimates against the SAME
     * snapshot so attribution cannot drift between mechanisms */
    struct mr_sched_scope scopes[64];
    int n = mr_sched_scopes(cfg->sys_root, ev->user_uid, scopes, 64);
    if (n <= 0) {
        out->status = 2;
        out->stop = MR_SCHED_STOP_NO_CANDIDATE;
        return;
    }

    /* pick the (mechanism, scope) with the largest estimate that passes its
     * gate, its cooldown, and has not been consumed this round */
    int64_t best_estimate = 0;
    int best_mech = MR_SCHED_NONE;
    int best_idx = -1;
    int any_gate_open = 0;
    for (int i = 0; i < n; i++) {
        if (scopes[i].cooldown_until_ms > ev->now_ms) continue;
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

    /* cooperative: no scope estimate exists before asking, but an opted-in
     * app can always be offered the round when nothing else was chosen */
    if (best_idx < 0 && mr_sched_gate_app_coop()) {
        best_mech = MR_SCHED_APP_COOP;
    }

    if (best_mech == MR_SCHED_NONE) {
        out->status = 2;
        /* gates closed vs nothing safe to act on: report the honest one */
        out->stop = any_gate_open ? MR_SCHED_STOP_NO_CANDIDATE
                                  : MR_SCHED_STOP_NO_MECHANISM;
        return;
    }

    int64_t budget = cfg->round_budget;
    if (budget > cfg->max_request) budget = cfg->max_request;
    out->mechanism = best_mech;
    int64_t accepted = 0;
    int64_t requested = 0;

    if (best_mech == MR_SCHED_APP_COOP) {
        int64_t r = mr_sched_execute_app_coop(NULL, cfg, 0, &accepted);
        if (r < 0) {
            out->status = 2;
            out->stop = MR_SCHED_STOP_APP_UNSUPPORTED;
            out->app_returned_bytes = 0;
            return;
        }
        out->app_returned_bytes = r;
        out->mem_available_after = (int64_t)ev->mem_available; /* re-measured
                                          by the caller; not fabricated here */
        out->psi_after_centi = out->psi_before_centi;
        out->status = 0;
        out->stop = MR_SCHED_STOP_NONE;
        return;
    }

    requested = best_estimate;
    if (requested > budget) requested = budget;
    out->requested_bytes = requested;
    snprintf(out->scope, sizeof(out->scope), "%s", scopes[best_idx].name);

    int64_t r;
    if (best_mech == MR_SCHED_SCOPE_FILE_FIRST)
        r = mr_sched_execute_scope_file_first(&scopes[best_idx], cfg,
                                              requested, &accepted);
    else
        r = mr_sched_execute_scope_slab(&scopes[best_idx], cfg,
                                        requested, &accepted);
    if (r < 0 && accepted <= 0) {
        out->status = 2;
        out->stop = MR_SCHED_STOP_NO_CANDIDATE;
        out->accepted_bytes = 0;
        return;
    }
    out->accepted_bytes = accepted;

    /* low-yield stop: accepted below the floor of what we asked */
    if (cfg->min_yield_percent > 0 && requested > 0 &&
        (uint64_t)accepted < pct((uint64_t)requested, cfg->min_yield_percent)) {
        out->status = 1;
        out->stop = MR_SCHED_STOP_LOW_YIELD;
        return;
    }

    /* the caller re-measures psi/avail after the round; the scheduler only
     * reports what it observed when it started — no fabricated after-values */
    out->mem_available_after = out->mem_available_before;
    out->psi_after_centi = out->psi_before_centi;
    out->status = 0;
    out->stop = MR_SCHED_STOP_NONE;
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
    case MR_SCHED_STOP_LOW_YIELD:
        return zh ? "实际收益低于预期下限（内核已在自行回收）"
                  : "yield below floor (the kernel is already reclaiming)";
    case MR_SCHED_STOP_PRESSURE_WORSE:
        return zh ? "系统压力过高或正在恶化，已拒绝操作"
                  : "machine pressure too high or worsening; refused";
    case MR_SCHED_STOP_COOLDOWN:
        return zh ? "该应用刚清理过，处于冷却期" : "target is cooling down";
    case MR_SCHED_STOP_APP_UNSUPPORTED:
        return zh ? "该应用没有提供官方协作释放接口（未伪造支持）"
                  : "app exposes no official cooperative-release interface";
    default:
        return zh ? "未知原因" : "unknown reason";
    }
}
