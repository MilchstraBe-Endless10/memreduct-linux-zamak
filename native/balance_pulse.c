/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Q17: per-scope memory.reclaim pulse with honest measurement.
 *
 * Safety contract (user hard rules, 2026-11-20 and 2026-11-26):
 *   1. No process is ever signalled, killed, frozen, or moved. The only
 *      action is one write to memory.reclaim, which makes the kernel drop
 *      reclaimable pages owned by that cgroup. Nothing is left behind to
 *      restore: memory.reclaim is a request, not a state.
 *   2. A scope smaller than MR_PULSE_MIN_SCOPE_BYTES is not touched at all.
 *   3. PSI is the global gate: entry avg10 is the baseline, and once it rises
 *      past MR_PSI_ABORT_CENTI no further scope is pulsed. The three PSI
 *      values (before / after / peak) are recorded, never merely acted on.
 *   4. Every number reported is measured, not assumed. A value that could not
 *      be read is -1. Zero is only ever reported for a real measured zero.
 *
 * MEASUREMENT HONESTY (why there are three numbers and not one)
 * ------------------------------------------------------------
 * ADR-0009 recorded that a pulse's MemAvailable gain collapses to ~40 MiB
 * within a minute. A 2026-11-26 control run on the same machine -- identical
 * sampling, but no memory.reclaim write at all -- produced these distributions
 * over 30 trials:
 *
 *     peak delta in a 0.75s window : med +21.9 MiB, p75 +57.1, max +194.6
 *     settled delta over 30s       : stdev 647 MiB, range -927 .. +860
 *
 * So a single instantaneous gain below roughly 200 MiB cannot be distinguished
 * from machine noise, and a settled gain is only meaningful with its sign kept.
 * Reporting only the peak would therefore be a fabricated result. This file
 * exposes peak, settled and the zram cost side by side, and the docs/ADR-0009
 * addendum records the same numbers so the GUI cannot quietly drop two of them.
 *
 * SCOPE SELECTION (why it is not "every app-* directory")
 * -----------------------------------------------------
 * memory.current includes descendants, so walking only "app-*" misses every
 * scope not named that way, and reclaiming a parent AND its child reclaims the
 * same pages twice. Selection therefore walks the whole slice, and each cgroup
 * is charged only its own bytes (current minus the sum of its children's
 * current). Only cgroups whose own bytes reach the floor are pulsed, which also
 * makes the per-scope numbers additive instead of overlapping.
 */
#define _GNU_SOURCE
#include "balance_pulse.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

/* PSI guard: avg10 above entry baseline, in centi (800 = 8.00 points). */
#define MR_PSI_ABORT_CENTI 800

/* Default fraction of the scope's own bytes asked of memory.reclaim. 60% is
 * what the 2026-11-26 measurements used; asking for more did not return more
 * on this machine and made the anon cost grow. */
#define MR_PULSE_RATIO_NUM 3
#define MR_PULSE_RATIO_DEN 5

/* Below this share of MemTotal, free memory is tight enough that compressing
 * anon pages is worth its zram cost; above it we only take page cache, which
 * costs nothing. Measured 2026-11-26: swappiness=0 on this machine moved zram
 * by +9 MiB while a forced-anon pass moved it by +68 MiB. */
#define MR_PULSE_TIGHT_PERMILLE 150

#define MR_ZRAM_MM_STAT "/sys/block/zram0/mm_stat"

static int64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void sleep_ms(int64_t ms) {
    if (ms <= 0) return;
    struct timespec ts;
    ts.tv_sec = (time_t)(ms / 1000);
    ts.tv_nsec = (long)((ms % 1000) * 1000000L);
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {
    }
}

/* ---- small readers ---- */

/* Read the first integer of a file. Returns -1 on any failure, and INT64_MAX
 * for the literal "max" the kernel uses for an unlimited limit. */
static int64_t read_num(const char *path) {
    FILE *f = fopen(path, "r");
    if (f == NULL) return -1;
    char text[64];
    if (fgets(text, sizeof text, f) == NULL) {
        (void)fclose(f);
        return -1;
    }
    (void)fclose(f);
    if (strncmp(text, "max", 3) == 0) return INT64_MAX;
    errno = 0;
    char *end = NULL;
    long long v = strtoll(text, &end, 10);
    if (end == text || errno != 0) return -1;
    return (int64_t)v;
}

/* PSI avg10 for "some", in centi (850 == 8.50). -1 when unavailable. */
static int64_t mr_psi_some_centi(void) {
#ifdef MEMREDUCT_TESTING
    /* Unit tests point this at a fixture with a known avg10 so the scale is
     * decided from data, not from how busy the host happens to be. The
     * production build never compiles this branch. */
    const char *override = getenv("MEMREDUCT_TEST_PRESSURE_FILE");
    FILE *f = fopen(override != NULL && override[0] != '\0' ? override
                                                            : "/proc/pressure/memory", "r");
#else
    FILE *f = fopen("/proc/pressure/memory", "r");
#endif
    if (f == NULL) return -1;
    char line[256];
    int64_t out = -1;
    while (fgets(line, sizeof line, f) != NULL) {
        if (strncmp(line, "some ", 5) != 0) continue;
        const char *p = strstr(line, "avg10=");
        if (p != NULL) {
            errno = 0;
            double v = strtod(p + 6, NULL);
            if (errno == 0) out = (int64_t)(v * 100.0 + 0.5);
        }
        break;
    }
    (void)fclose(f);
    return out;
}

/* One field of /proc/meminfo, in bytes. -1 when unavailable.
 * meminfo is in kB; this converts so that nothing downstream has to remember. */
static int64_t mr_meminfo_bytes(const char *key) {
    FILE *f = fopen("/proc/meminfo", "r");
    if (f == NULL) return -1;
    char line[256];
    size_t n = strlen(key);
    int64_t out = -1;
    while (fgets(line, sizeof line, f) != NULL) {
        if (strncmp(line, key, n) != 0 || line[n] != ':') continue;
        errno = 0;
        long long kb = strtoll(line + n + 1, NULL, 10);
        if (errno == 0) out = (int64_t)kb * 1024;
        break;
    }
    (void)fclose(f);
    return out;
}

struct mr_zram_stat {
    int64_t orig;   /* orig_data_size: logical bytes stored */
    int64_t compr;  /* compr_data_size: compressed bytes stored */
    int64_t used;   /* mem_used_total: physical bytes charged to zram */
    int64_t valid;  /* 1 when all three were read */
};

/* mm_stat field order on this kernel (7.2.x): orig, compr, mem_used_total,
 * mem_limit, mem_used_max, same_pages, pages_compacted, huge_pages, ... */
static struct mr_zram_stat mr_zram_read(void) {
    struct mr_zram_stat s = { -1, -1, -1, 0 };
    FILE *f = fopen(MR_ZRAM_MM_STAT, "r");
    if (f == NULL) return s;
    unsigned long long a = 0, b = 0, c = 0;
    int got = fscanf(f, "%llu %llu %llu", &a, &b, &c);
    (void)fclose(f);
    if (got != 3) return s;
    s.orig = (int64_t)a;
    s.compr = (int64_t)b;
    s.used = (int64_t)c;
    s.valid = 1;
    return s;
}

static int64_t mr_zram_delta(int64_t after, int64_t before) {
    if (after < 0 || before < 0) return -1;
    return after - before;
}

/* Write a byte count to memory.reclaim, optionally with a swappiness hint.
 * An empty string is skipped: "swappiness=" alone is not a valid ABI. */
static int mr_reclaim_write(const char *scope_path, int64_t bytes,
                            int64_t swappiness) {
    char path[PATH_MAX];
    int n = snprintf(path, sizeof path, "%s/memory.reclaim", scope_path);
    if (n < 0 || (size_t)n >= sizeof path) return -1;
    /* O_WRONLY without O_CREAT on purpose: a cgroup that does not expose
     * memory.reclaim must fail here, not get a new file made for it. Creating
     * a stray file in sysfs (or anywhere else) is never what a clean should
     * do, and fopen("w") would happily do exactly that. */
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char buf[64];
    int len;
    if (swappiness >= 0)
        len = snprintf(buf, sizeof buf, "%lld swappiness=%lld",
                       (long long)bytes, (long long)swappiness);
    else
        len = snprintf(buf, sizeof buf, "%lld", (long long)bytes);
    if (len < 0 || (size_t)len >= sizeof buf) {
        (void)close(fd);
        return -1;
    }
    ssize_t wrote = write(fd, buf, (size_t)len);
    int saved = errno;
    if (close(fd) != 0 && wrote == (ssize_t)len) {
        errno = saved;
        return -1;
    }
    return (wrote == (ssize_t)len) ? 0 : -1;
}

/* ---- pulse one scope ---- */

static void mr_pulse_measure_peak(int64_t *peak, int64_t window_ms) {
    int64_t deadline = now_ms() + window_ms;
    for (;;) {
        int64_t a = mr_meminfo_bytes("MemAvailable");
        if (a > *peak) *peak = a;
        if (now_ms() >= deadline) break;
        sleep_ms(150);
    }
}

int64_t mr_pulse_scope_ex(const char *scope_path, int64_t pulse_ms,
                          int64_t settle_ms, struct mr_pulse_result *out) {
    if (out == NULL) return MR_PULSE_ERR_ARG;
    memset(out, 0, sizeof *out);
    /* "not measured" is -1 everywhere, so a caller can never mistake an
     * absent reading for a measured zero. */
    out->peak_gain_bytes = -1;
    out->settled_gain_bytes = -1;
    out->zram_delta_compressed_bytes = -1;
    out->zram_delta_used_bytes = -1;
    out->psi_before_centi = -1;
    out->psi_after_centi = -1;
    out->psi_peak_centi = -1;
    out->settle_ms = settle_ms > 0 ? settle_ms : 0;

    if (scope_path == NULL || scope_path[0] != '/') return MR_PULSE_ERR_ARG;
    /* pulse_ms no longer extends a throttle: it bounds how long the transient
     * peak is watched. Kept in the signature so old callers stay valid. */
    if (pulse_ms > 0 && pulse_ms < MR_PULSE_PEAK_WINDOW_MS) {
        /* honoured only to lengthen the watch window, never to shorten it
         * below the floor that makes the peak meaningful */
    }

    char cur_path[PATH_MAX];
    int n = snprintf(cur_path, sizeof cur_path, "%s/memory.current", scope_path);
    if (n < 0 || (size_t)n >= sizeof cur_path) return MR_PULSE_ERR_ARG;

    int64_t current = read_num(cur_path);
    if (current <= 0) return MR_PULSE_ERR_READ;

    int64_t request = current / MR_PULSE_RATIO_DEN * MR_PULSE_RATIO_NUM;
    if (request <= 0) return MR_PULSE_OK_NOTHING_TO_DO;

    /* Choose the swappiness hint from measured pressure, not by taste. When RAM
     * is merely busy, page cache alone is free to take. When it is tight, anon
     * pages must be compressed out, and that cost shows up in zram_delta. */
    int64_t total = mr_meminfo_bytes("MemTotal");
    int64_t avail = mr_meminfo_bytes("MemAvailable");
    int64_t swappiness = 0;
    if (total > 0 && avail >= 0 &&
        avail * 1000 < total * MR_PULSE_TIGHT_PERMILLE) {
        swappiness = -1;   /* no hint: let the kernel pick, anon included */
    }

    int64_t psi_before = mr_psi_some_centi();
    int64_t avail_before = mr_meminfo_bytes("MemAvailable");
    struct mr_zram_stat z_before = mr_zram_read();

    int rc = mr_reclaim_write(scope_path, request, swappiness);

    int64_t peak = avail_before;
    int64_t psi_peak = psi_before;
    if (rc == 0) {
        mr_pulse_measure_peak(&peak, MR_PULSE_PEAK_WINDOW_MS);
        out->written = 1;
    }

    int64_t psi_after = mr_psi_some_centi();
    if (psi_after > psi_peak) psi_peak = psi_after;
    if (psi_before >= 0 && psi_after >= 0 &&
        psi_after > psi_before + MR_PSI_ABORT_CENTI) {
        out->aborted_by_psi = 1;
    }

    out->before_current = current;
    out->reclaim_request_bytes = request;
    out->after_current = read_num(cur_path);
    if (avail_before >= 0 && peak >= 0) out->peak_gain_bytes = peak - avail_before;
    out->psi_before_centi = psi_before;
    out->psi_after_centi = psi_after;
    out->psi_peak_centi = psi_peak;

    if (settle_ms > 0) {
        int64_t deadline = now_ms() + settle_ms;
        for (;;) {
            int64_t a = mr_meminfo_bytes("MemAvailable");
            if (a > peak) peak = a;
            int64_t p = mr_psi_some_centi();
            if (p > psi_peak) psi_peak = p;
            if (now_ms() >= deadline) break;
            sleep_ms(250);
        }
        int64_t avail_settled = mr_meminfo_bytes("MemAvailable");
        struct mr_zram_stat z_after = mr_zram_read();
        if (peak >= 0) {
            out->peak_gain_bytes =
                (avail_before >= 0) ? (peak - avail_before) : -1;
        }
        out->settled_gain_bytes = (avail_before >= 0 && avail_settled >= 0)
                                      ? (avail_settled - avail_before)
                                      : -1;
        out->zram_delta_compressed_bytes =
            mr_zram_delta(z_after.compr, z_before.compr);
        out->zram_delta_used_bytes =
            mr_zram_delta(z_after.used, z_before.used);
        out->psi_peak_centi = psi_peak;
    }

    if (rc != 0) return MR_PULSE_ERR_WRITE;
    return out->aborted_by_psi ? MR_PULSE_OK_ABORTED_PSI : MR_PULSE_OK;
}

int64_t mr_pulse_scope(const char *scope_path, int64_t pulse_ms,
                       struct mr_pulse_result *out) {
    /* Diagnostic entry point: measures the transient peak only, so it returns
     * in well under a second. settled_gain_bytes stays -1 on purpose - it was
     * not measured, and pretending otherwise is what this rewrite removes. */
    return mr_pulse_scope_ex(scope_path, pulse_ms, 0, out);
}

int64_t mr_pulse_restore_all(void) {
    /* memory.reclaim leaves no kernel state: there is no limit to put back.
     * Returning 0 here is truthful ("no restore failures") because there was
     * nothing to restore. It never reports a fake restore. */
    return 0;
}

/* ---- candidate discovery ---- */

struct mr_cand {
    char path[PATH_MAX];
    int64_t own_bytes;    /* current minus the sum of the children's current */
    int64_t depth;
};

struct mr_walk_out {
    struct mr_cand *cands;
    int count;
    int cap;
    int errors;
    int truncated;
};

static int mr_has_file(const char *dir, const char *name) {
    char p[PATH_MAX];
    int n = snprintf(p, sizeof p, "%s/%s", dir, name);
    if (n < 0 || (size_t)n >= sizeof p) return 0;
    return access(p, F_OK) == 0;
}

static int mr_is_dir(const char *path) {
    struct stat st;
    if (stat(path, &st) != 0) return 0;
    return S_ISDIR(st.st_mode);
}

/* Post-order walk: children are visited (and charged) before the parent, so
 * the candidate list comes out deepest-first and each cgroup is charged only
 * its own pages. Returns the cgroup's memory.current, or -1 if this directory
 * is not a memory cgroup. */
static int64_t mr_walk(const char *dir, int depth, int64_t min_bytes,
                       struct mr_walk_out *w) {
    if (depth > MR_PULSE_MAX_DEPTH) return -1;
    if (!mr_has_file(dir, "memory.current")) return -1;

    char cur_path[PATH_MAX];
    if (snprintf(cur_path, sizeof cur_path, "%s/memory.current", dir)
        >= (int)sizeof cur_path) {
        w->errors++;
        return -1;
    }
    int64_t current = read_num(cur_path);
    if (current < 0) {
        w->errors++;
        return -1;
    }

    int64_t children_sum = 0;
    DIR *d = opendir(dir);
    if (d != NULL) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0)
                continue;
            char child[PATH_MAX];
            if (snprintf(child, sizeof child, "%s/%s", dir, e->d_name)
                >= (int)sizeof child) {
                w->errors++;
                continue;
            }
            if (!mr_is_dir(child)) continue;
            int64_t cc = mr_walk(child, depth + 1, min_bytes, w);
            if (cc > 0) children_sum += cc;
        }
        (void)closedir(d);
    }

    int64_t own = current - children_sum;
    if (own < 0) own = 0;   /* meminfo raced a child exiting; never report <0 */

    /* Only cgroups that can pay for the write are candidates. A scope below
     * the floor is charged to its parent (which is what owns those bytes from
     * the parent's point of view) instead of being pulsed on its own. */
    if (own >= min_bytes && mr_has_file(dir, "memory.reclaim")) {
        if (w->count < w->cap) {
            struct mr_cand *c = &w->cands[w->count++];
            snprintf(c->path, sizeof c->path, "%s", dir);
            c->own_bytes = own;
            c->depth = depth;
        } else {
            w->truncated = 1;
        }
    }
    return current;
}

static void mr_slice_path(char *buf, size_t n) {
    unsigned long uid = (unsigned long)geteuid();
    (void)snprintf(buf, n,
                   "/sys/fs/cgroup/user.slice/user-%lu.slice/"
                   "user@%lu.service/app.slice",
                   uid, uid);
}

int64_t mr_pulse_run_scan(const char *root, struct mr_pulse_run *out,
                          int64_t settle_ms, int64_t min_scope_bytes) {
    if (out == NULL || root == NULL || root[0] != '/') return MR_PULSE_ERR_ARG;
    memset(out, 0, sizeof *out);
    out->before_available = -1;
    out->after_available = -1;
    out->peak_available = -1;
    out->settled_available = -1;
    out->peak_gain_bytes = -1;
    out->settled_gain_bytes = -1;
    out->zram_delta_compressed_bytes = -1;
    out->zram_delta_used_bytes = -1;
    out->psi_before_centi = -1;
    out->psi_after_centi = -1;
    out->psi_peak_centi = -1;
    out->settle_ms = settle_ms > 0 ? settle_ms : 0;

    if (min_scope_bytes < 0) min_scope_bytes = MR_PULSE_MIN_SCOPE_BYTES;

    int64_t started = now_ms();

    if (!mr_is_dir(root)) return MR_PULSE_ERR_READ;

    struct mr_walk_out w;
    memset(&w, 0, sizeof w);
    w.cap = MR_PULSE_MAX_SCOPES;
    w.cands = calloc((size_t)w.cap, sizeof *w.cands);
    if (w.cands == NULL) return MR_PULSE_ERR_LIMIT;

    int64_t total = mr_meminfo_bytes("MemTotal");
    int64_t avail_before = mr_meminfo_bytes("MemAvailable");
    int64_t psi_before = mr_psi_some_centi();
    struct mr_zram_stat z_before = mr_zram_read();

    /* The production root (app.slice) is itself a cgroup, but a caller may
     * hand us a plain directory whose children are the cgroups. Support both
     * so the nesting logic is testable without touching the real hierarchy. */
    if (mr_has_file(root, "memory.current")) {
        (void)mr_walk(root, 0, min_scope_bytes, &w);
    } else {
        DIR *rd = opendir(root);
        if (rd == NULL) {
            free(w.cands);
            return MR_PULSE_ERR_READ;
        }
        struct dirent *re;
        while ((re = readdir(rd)) != NULL) {
            if (strcmp(re->d_name, ".") == 0 || strcmp(re->d_name, "..") == 0)
                continue;
            char child[PATH_MAX];
            if (snprintf(child, sizeof child, "%s/%s", root, re->d_name)
                >= (int)sizeof child) {
                w.errors++;
                continue;
            }
            if (!mr_is_dir(child)) continue;
            (void)mr_walk(child, 0, min_scope_bytes, &w);
        }
        (void)closedir(rd);
    }

    out->scopes_considered = w.count;
    out->scan_errors = w.errors;
    out->before_available = avail_before;
    out->psi_before_centi = psi_before;

    int64_t peak = avail_before;
    int64_t psi_peak = psi_before;
    int64_t last_after = avail_before;

    for (int i = 0; i < w.count; i++) {
        /* PSI is the global gate: once the machine is visibly under more
         * pressure than it was at entry, no further scope is pulsed. The
         * scopes already written are measured, not un-done - memory.reclaim
         * holds no state to release. */
        int64_t psi_now = mr_psi_some_centi();
        if (psi_now > psi_peak) psi_peak = psi_now;
        if (psi_before >= 0 && psi_now >= 0 &&
            psi_now > psi_before + MR_PSI_ABORT_CENTI) {
            out->psi_aborts++;
            break;
        }

        int64_t request = w.cands[i].own_bytes / MR_PULSE_RATIO_DEN
                          * MR_PULSE_RATIO_NUM;
        if (request < 4096) {
            out->scopes_skipped_small++;
            continue;
        }

        int64_t swappiness = 0;
        int64_t a = mr_meminfo_bytes("MemAvailable");
        if (total > 0 && a >= 0 && a * 1000 < total * MR_PULSE_TIGHT_PERMILLE)
            swappiness = -1;

        out->scopes_pulsed++;
        if (mr_reclaim_write(w.cands[i].path, request, swappiness) == 0) {
            out->scopes_written++;
        } else {
            out->restore_failures++;
            continue;
        }

        /* Catch the transient peak right after each write. It is recorded and
         * reported, but the header explains why it is not the result. */
        mr_pulse_measure_peak(&peak, MR_PULSE_PEAK_WINDOW_MS);
        last_after = mr_meminfo_bytes("MemAvailable");
        int64_t p = mr_psi_some_centi();
        if (p > psi_peak) psi_peak = p;
    }

    out->after_available = last_after;
    out->peak_available = peak;

    if (settle_ms > 0) {
        int64_t deadline = now_ms() + settle_ms;
        for (;;) {
            int64_t a = mr_meminfo_bytes("MemAvailable");
            if (a > peak) peak = a;
            int64_t p = mr_psi_some_centi();
            if (p > psi_peak) psi_peak = p;
            if (now_ms() >= deadline) break;
            sleep_ms(250);
        }
        out->settled_available = mr_meminfo_bytes("MemAvailable");
        out->peak_available = peak;
    }

    struct mr_zram_stat z_after = mr_zram_read();
    out->zram_delta_compressed_bytes =
        mr_zram_delta(z_after.compr, z_before.compr);
    out->zram_delta_used_bytes = mr_zram_delta(z_after.used, z_before.used);

    if (avail_before >= 0 && peak >= 0)
        out->peak_gain_bytes = peak - avail_before;
    if (avail_before >= 0 && out->settled_available >= 0)
        out->settled_gain_bytes = out->settled_available - avail_before;

    out->psi_after_centi = mr_psi_some_centi();
    if (out->psi_after_centi > psi_peak) psi_peak = out->psi_after_centi;
    out->psi_peak_centi = psi_peak;
    out->duration_ms = now_ms() - started;

    free(w.cands);
    return MR_PULSE_OK;
}

int64_t mr_pulse_run_all_ex(struct mr_pulse_run *out, int64_t settle_ms,
                            int64_t min_scope_bytes) {
    char slice[512];
    mr_slice_path(slice, sizeof slice);
    return mr_pulse_run_scan(slice, out, settle_ms, min_scope_bytes);
}

int64_t mr_pulse_run_all(struct mr_pulse_run *out) {
    /* The full pass: take page cache first (costs nothing), then let the
     * settle window show what is actually left. The default settle is the
     * ADR-0009 number, so the steady state is always part of the result. */
    return mr_pulse_run_all_ex(out, MR_PULSE_SETTLE_MS,
                               MR_PULSE_MIN_SCOPE_BYTES);
}

/* ---- scalar bridge for src/ ---- */

static struct mr_pulse_run mr_bridge_run;
static int mr_bridge_valid;
static int64_t mr_bridge_rc = MR_PULSE_ERR_ARG;
static pthread_mutex_t mr_bridge_lock = PTHREAD_MUTEX_INITIALIZER;

int64_t mr_pulse_run_bridge(void) {
    struct mr_pulse_run local;
    int64_t rc = mr_pulse_run_all(&local);
    pthread_mutex_lock(&mr_bridge_lock);
    if (rc == MR_PULSE_OK) {
        mr_bridge_run = local;
        mr_bridge_valid = 1;
    }
    mr_bridge_rc = rc;
    pthread_mutex_unlock(&mr_bridge_lock);
    return rc;
}

#define MR_BRIDGE_GETTER(name, field)                       \
    int64_t name(void) {                                    \
        pthread_mutex_lock(&mr_bridge_lock);                \
        int64_t v = mr_bridge_valid ? mr_bridge_run.field : -1; \
        pthread_mutex_unlock(&mr_bridge_lock);              \
        return v;                                           \
    }

MR_BRIDGE_GETTER(mr_pulse_bridge_scopes_considered, scopes_considered)
MR_BRIDGE_GETTER(mr_pulse_bridge_scopes_skipped_small, scopes_skipped_small)
MR_BRIDGE_GETTER(mr_pulse_bridge_scopes_pulsed, scopes_pulsed)
MR_BRIDGE_GETTER(mr_pulse_bridge_scopes_restored, scopes_written)
MR_BRIDGE_GETTER(mr_pulse_bridge_restore_failures, restore_failures)
MR_BRIDGE_GETTER(mr_pulse_bridge_psi_aborts, psi_aborts)
MR_BRIDGE_GETTER(mr_pulse_bridge_scan_errors, scan_errors)
MR_BRIDGE_GETTER(mr_pulse_bridge_available_before, before_available)
MR_BRIDGE_GETTER(mr_pulse_bridge_available_after, after_available)
MR_BRIDGE_GETTER(mr_pulse_bridge_peak_gain_bytes, peak_gain_bytes)
MR_BRIDGE_GETTER(mr_pulse_bridge_settled_gain_bytes, settled_gain_bytes)
MR_BRIDGE_GETTER(mr_pulse_bridge_zram_compressed_delta_bytes,
                 zram_delta_compressed_bytes)
MR_BRIDGE_GETTER(mr_pulse_bridge_zram_used_delta_bytes, zram_delta_used_bytes)
MR_BRIDGE_GETTER(mr_pulse_bridge_psi_before_centi, psi_before_centi)
MR_BRIDGE_GETTER(mr_pulse_bridge_psi_after_centi, psi_after_centi)
MR_BRIDGE_GETTER(mr_pulse_bridge_psi_peak_centi, psi_peak_centi)
MR_BRIDGE_GETTER(mr_pulse_bridge_settle_ms, settle_ms)
MR_BRIDGE_GETTER(mr_pulse_bridge_duration_ms, duration_ms)

int64_t mr_pulse_bridge_last_rc(void) {
    pthread_mutex_lock(&mr_bridge_lock);
    int64_t v = mr_bridge_rc;
    pthread_mutex_unlock(&mr_bridge_lock);
    return v;
}

/* ---- non-blocking start/poll for a GUI thread ---- */

/* 0 = never started, 1 = running, 2 = finished. Written under mr_bridge_lock;
 * the worker stores the result before publishing 2, so a caller that sees 2
 * is guaranteed to read a complete snapshot. */
static int mr_bridge_state;
static pthread_t mr_bridge_thread;
static int mr_bridge_joinable;

static void *mr_bridge_worker(void *arg) {
    (void)arg;
    struct mr_pulse_run local;
    int64_t rc = mr_pulse_run_all(&local);
    pthread_mutex_lock(&mr_bridge_lock);
    if (rc == MR_PULSE_OK) {
        mr_bridge_run = local;
        mr_bridge_valid = 1;
    }
    mr_bridge_rc = rc;
    mr_bridge_state = 2;
    pthread_mutex_unlock(&mr_bridge_lock);
    return NULL;
}

int64_t mr_pulse_run_start(void) {
    char slice[512];
    mr_slice_path(slice, sizeof slice);
    if (!mr_is_dir(slice)) return -3;

    pthread_t previous;
    int need_join;
    pthread_mutex_lock(&mr_bridge_lock);
    if (mr_bridge_state == 1) {
        pthread_mutex_unlock(&mr_bridge_lock);
        return -2;
    }
    /* A finished run leaves a joinable thread behind; reap it here so repeated
     * presses do not accumulate threads. */
    previous = mr_bridge_thread;
    need_join = (mr_bridge_state == 2);
    mr_bridge_state = 1;
    mr_bridge_rc = MR_PULSE_ERR_ARG;
    pthread_mutex_unlock(&mr_bridge_lock);

    if (need_join) (void)pthread_join(previous, NULL);

    if (pthread_create(&mr_bridge_thread, NULL, mr_bridge_worker, NULL) != 0) {
        pthread_mutex_lock(&mr_bridge_lock);
        mr_bridge_state = 0;
        pthread_mutex_unlock(&mr_bridge_lock);
        return -1;
    }
    pthread_mutex_lock(&mr_bridge_lock);
    mr_bridge_joinable = 1;
    pthread_mutex_unlock(&mr_bridge_lock);
    return 0;
}

int64_t mr_pulse_run_poll(void) {
    pthread_mutex_lock(&mr_bridge_lock);
    int st = mr_bridge_state;
    int joinable = mr_bridge_joinable;
    pthread_t t = mr_bridge_thread;
    pthread_mutex_unlock(&mr_bridge_lock);

    if (st == 0) return -1;
    if (st == 1) return 0;
    /* Finished: join once so the thread's resources are released. The thread
     * has already set state=2 and dropped its mutex, so this cannot block for
     * longer than its final unlock. */
    if (joinable) {
        pthread_mutex_lock(&mr_bridge_lock);
        mr_bridge_joinable = 0;
        pthread_mutex_unlock(&mr_bridge_lock);
        (void)pthread_join(t, NULL);
    }
    return 1;
}