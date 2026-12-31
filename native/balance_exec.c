/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * The unprivileged execute path for balanced clean (Issue #12).
 *
 * Measured on the target host: with the `memory` controller delegated to the
 * user session, every `app-*.scope` in the user's slice has `memory.reclaim`
 * owned by that user with mode 0200. A uid-1000 process can open and write it,
 * for its own scopes and for other apps' scopes. No pkexec, no Polkit, no root.
 *
 * That fact is the whole reason this file exists rather than routing the
 * balanced action through crossproc_helper.c.
 */
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "balance_exec.h"
#include "balance_reclaim.h"

#ifndef PATH_MAX
#define PATH_MAX 4096
#endif

#define MIB (1024ull * 1024ull)
#define RECLAIM_FILE "memory.reclaim"

static int64_t bal_exec_page_size(void)
{
    long v = sysconf(_SC_PAGESIZE);
    return v > 0 ? (int64_t)v : 4096;
}

/* A scope name must be a bare name. Anything that could escape the root, or
 * that names a path, is refused rather than normalised: normalising a hostile
 * name is how a "confined" open becomes an unconfined one. */
static int scope_name_is_bare(const char *name)
{
    if (name == NULL || name[0] == '\0') return 0;
    if (name[0] == '/' || name[0] == '.') return 0;
    for (const char *p = name; *p != '\0'; p++) {
        if (*p == '/' || *p == '\\') return 0;
    }
    return 1;
}

int mr_bal_exec_open_scope(const char *scope_root, const char *scope_name)
{
    if (scope_root == NULL || !scope_name_is_bare(scope_name)) {
        errno = EINVAL;
        return -1;
    }
    int root_fd = open(scope_root, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (root_fd < 0) return -1;
    /* O_NOFOLLOW on the scope itself: a symlink planted in the root would
     * otherwise let the caller read or write a cgroup outside its slice. */
    int scope_fd = openat(root_fd, scope_name,
                          O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    int saved = errno;
    (void)close(root_fd);
    if (scope_fd < 0) {
        errno = saved;
        return -1;
    }
    return scope_fd;
}

/* The scope directory's owner is the uid whose cgroup it is. Reading it from
 * the fd, not from the path, means a rename between open and use cannot
 * redirect the check to a different directory. */
int64_t mr_bal_exec_probe(int scope_fd, uint32_t expected_uid)
{
    if (scope_fd < 0) return MR_BAL_EXEC_BAD_REQUEST;

    struct stat scope_info;
    if (fstat(scope_fd, &scope_info) != 0) return MR_BAL_EXEC_REFUSED;
    if (!S_ISDIR(scope_info.st_mode)) return MR_BAL_EXEC_REFUSED;
    if ((uint32_t)scope_info.st_uid != expected_uid) return MR_BAL_EXEC_WRONG_OWNER;

    struct stat control;
    if (fstatat(scope_fd, RECLAIM_FILE, &control, AT_SYMLINK_NOFOLLOW) != 0) {
        /* ENOENT means the `memory` controller is not delegated to this
         * level, which is a different answer from "refused". */
        return errno == ENOENT ? MR_BAL_EXEC_NOT_DELEGATED : MR_BAL_EXEC_REFUSED;
    }
    if (!S_ISREG(control.st_mode)) return MR_BAL_EXEC_REFUSED;
    if ((uint32_t)control.st_uid != expected_uid) return MR_BAL_EXEC_WRONG_OWNER;

    /* A zero-byte request parses the parameter list and, measured on this host,
     * reclaimed exactly 0 bytes. It therefore answers "will this kernel take
     * swappiness=0 here" without touching a page. (A non-zero request that
     * returns EAGAIN can still have reclaimed: see the note in mr_bal_exec_run.) */
    int fd = openat(scope_fd, RECLAIM_FILE, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return MR_BAL_EXEC_REFUSED;
    ssize_t written = mr_bal_write(fd, "0 swappiness=0", 14);
    /* Read the seam's recorded errno rather than this function's: the write may
     * have gone through an injected hook, and then errno here is whatever the
     * last unrelated libc call left behind. */
    int saved = (written == 14) ? 0 : mr_bal_write_errno();
    (void)close(fd);
    if (written == 14) return MR_BAL_EXEC_OK;
    if (saved == EINVAL) {
        /* The kernel does not understand the parameter here. Without it the
         * write would reclaim anonymous pages, so this is a hard refusal. */
        return MR_BAL_EXEC_REFUSED;
    }
    return MR_BAL_EXEC_REFUSED;
}

static int read_scope_stat(int scope_fd, const char *key, int64_t *out)
{
    int fd = openat(scope_fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    char text[4096];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    size_t key_length = strlen(key);
    for (char *line = text; *line != '\0';) {
        char *line_end = strchr(line, '\n');
        if (line_end == NULL) line_end = line + strlen(line);
        if ((size_t)(line_end - line) > key_length &&
            strncmp(line, key, key_length) == 0 && line[key_length] == ' ') {
            uint64_t value = 0;
            int digits = 0;
            for (char *p = line + key_length + 1; *p >= '0' && *p <= '9'; p++) {
                value = value * 10u + (uint64_t)(*p - '0');
                digits++;
            }
            if (digits > 0) {
                *out = (int64_t)value;
                return 0;
            }
            return -1;
        }
        if (*line_end == '\0') break;
        line = line_end + 1;
    }
    return -1;
}

static int read_scope_number(int scope_fd, const char *name, int64_t *out)
{
    int fd = openat(scope_fd, name, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    char text[64];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    uint64_t value = 0;
    int digits = 0;
    for (char *p = text; *p >= '0' && *p <= '9'; p++) {
        value = value * 10u + (uint64_t)(*p - '0');
        digits++;
    }
    if (digits == 0) return -1;
    *out = (int64_t)value;
    return 0;
}

static void snapshot_scope(int scope_fd, int64_t *current, int64_t *anon,
                           int64_t *file)
{
    *current = -1;
    *anon = -1;
    *file = -1;
    (void)read_scope_number(scope_fd, "memory.current", current);
    (void)read_scope_stat(scope_fd, "anon", anon);
    (void)read_scope_stat(scope_fd, "file", file);
}

/* D2 refault sampling for the scope, in bytes: workingset_refault_file when
 * the kernel exposes it, falling back to the pgrefault series. Both are page
 * counts in cgroup v2 memory.stat — the same convention balance_reclaim.c's
 * adaptive run uses. -1 when neither exists, which the caller must present
 * as "refault unmonitored", never as "no refault". */
static int64_t scope_refault_bytes(int scope_fd)
{
    int64_t pages = -1;
    if (read_scope_stat(scope_fd, "workingset_refault_file", &pages) == 0)
        return pages * bal_exec_page_size();
    if (read_scope_stat(scope_fd, "pgrefault", &pages) == 0)
        return pages * bal_exec_page_size();
    return -1;
}

static int reclaim_batch(int scope_fd, uint64_t bytes, uint32_t *saved_errno)
{
    *saved_errno = 0;
    int fd = openat(scope_fd, RECLAIM_FILE, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        *saved_errno = (uint32_t)errno;
        return -1;
    }
    char value[64];
    int length = snprintf(value, sizeof(value), "%llu swappiness=0",
                          (unsigned long long)bytes);
    if (length <= 0 || (size_t)length >= sizeof(value)) {
        (void)close(fd);
        *saved_errno = (uint32_t)EINVAL;
        return -1;
    }
    errno = 0;
    ssize_t written = mr_bal_write(fd, value, (size_t)length);
    int saved = errno;
    (void)close(fd);
    if (written != (ssize_t)length) {
        *saved_errno = (uint32_t)(written < 0 ? saved : EIO);
        return -1;
    }
    return 0;
}

/* The machine's PSI some-rate, shared with balance_reclaim.c so both layers
 * of the execution chain read the same source and a test fixture can override
 * it once for both. */
static uint32_t read_psi_some_centi(void)
{
    return mr_bal_psi_some_centi();
}

/* ---- honest-measurement readers (Q17 follow-up) -------------------------
 *
 * TODO(measurement): these mirror the readers in balance_pulse.c, which is
 * where the algorithm was first worked out. They are duplicated rather than
 * shared because balance_pulse.c is a separate translation unit that the
 * product path does not call, and moving the readers into a new header would
 * widen this change beyond the reclaim executor. When someone decides what to
 * do with balance_pulse.c (see docs/ADR/0009 addendum), the two copies should
 * collapse into one shared header.
 */

/* /proc/meminfo field in bytes, or -1. meminfo is kB; convert once here. */
static int64_t mr_exec_meminfo_bytes(const char *key)
{
    int fd = open("/proc/meminfo", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char text[4096];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    size_t n = strlen(key);
    /* Match "<key>:" at a line start, so "Cached" cannot match "SwapCached". */
    for (char *line = text; line != NULL && *line != '\0'; ) {
        if (strncmp(line, key, n) == 0 && line[n] == ':') {
            const char *p = line + n + 1;
            while (*p == ' ' || *p == '\t') p++;
            int64_t value = 0;
            int digits = 0;
            while (*p >= '0' && *p <= '9') {
                value = value * 10 + (*p - '0');
                p++;
                digits++;
            }
            return digits > 0 ? value * 1024 : -1;
        }
        char *nl = strchr(line, '\n');
        line = nl == NULL ? NULL : nl + 1;
    }
    return -1;
}

/* zram0's (orig_data_size, compr_data_size, mem_used_total), in bytes.
 * Returns 0 and fills all three, or -1 when any is unavailable. */
static int mr_exec_zram_read(int64_t *orig, int64_t *compr, int64_t *used)
{
    int fd = open("/sys/block/zram0/mm_stat", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    char text[512];
    ssize_t got = read(fd, text, sizeof(text) - 1);
    (void)close(fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    long long a = 0, b = 0, c = 0;
    if (sscanf(text, "%lld %lld %lld", &a, &b, &c) != 3) return -1;
    *orig = (int64_t)a; *compr = (int64_t)b; *used = (int64_t)c;
    return 0;
}

static int64_t mr_exec_zram_delta(int64_t after, int64_t before)
{
    if (after < 0 || before < 0) return -1;
    return after - before;
}

/* ---- session target ------------------------------------------------------ */

/* Walk /proc/self/cgroup up to the `user@<uid>.service` component. The balanced
 * path must never be able to address a cgroup outside the caller's own session,
 * so the walk stops there and returns "" when it is absent. */
const char *mr_bal_exec_session_root(void)
{
    static char root[PATH_MAX];
    static int ready;
    if (ready) return root;
    ready = 1;
    root[0] = '\0';

    FILE *fp = fopen("/proc/self/cgroup", "r");
    if (fp == NULL) return root;
    char line[PATH_MAX];
    char rel[PATH_MAX];
    rel[0] = '\0';
    while (fgets(line, sizeof(line), fp) != NULL) {
        /* cgroup v2 unified line is "0::/path". */
        if (strncmp(line, "0::", 3) != 0) continue;
        char *nl = strchr(line, '\n');
        if (nl != NULL) *nl = '\0';
        snprintf(rel, sizeof(rel), "%s", line + 3);
        break;
    }
    (void)fclose(fp);
    if (rel[0] != '/' ) return root;

    /* Find "/user@<n>.service" and cut right after it. */
    char *at = strstr(rel, "/user@");
    if (at == NULL) return root;
    char *dot_service = strstr(at, ".service");
    if (dot_service == NULL) return root;
    char *cut = dot_service + strlen(".service");
    size_t keep = (size_t)(cut - rel);
    if (keep == 0 || keep >= sizeof(rel)) return root;
    snprintf(root, sizeof(root), "/sys/fs/cgroup%.*s", (int)keep, rel);
    return root;
}

int mr_bal_exec_open_session(const char *session_path)
{
    if (session_path == NULL || session_path[0] != '/') {
        errno = EINVAL;
        return -1;
    }
    /* O_DIRECTORY only; not O_NOFOLLOW, because /sys/fs/cgroup entries are
     * not symlinks and refusing them would reject the legitimate path. */
    return open(session_path, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
}

int64_t mr_bal_exec_session_probe(int fd, uint32_t expected_uid)
{
    /* Same check as a scope: the directory owner is the uid whose cgroup it
     * is, read from the fd so a rename cannot redirect it. */
    return mr_bal_exec_probe(fd, expected_uid);
}

int64_t mr_bal_exec_session_file_bytes(int fd)
{
    if (fd < 0) return -1;
    int stat_fd = openat(fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (stat_fd < 0) return -1;
    char text[8192];
    ssize_t got = read(stat_fd, text, sizeof(text) - 1);
    (void)close(stat_fd);
    if (got <= 0) return -1;
    text[got] = '\0';
    for (char *line = text; *line != '\0';) {
        char *line_end = strchr(line, '\n');
        if (line_end == NULL) line_end = line + strlen(line);
        if (strncmp(line, "file ", 5) == 0) {
            uint64_t value = 0;
            int digits = 0;
            for (char *p = line + 5; *p >= '0' && *p <= '9'; p++) {
                value = value * 10u + (uint64_t)(*p - '0');
                digits++;
            }
            return digits > 0 ? (int64_t)value : -1;
        }
        if (*line_end == '\0') break;
        line = line_end + 1;
    }
    return -1;
}

int64_t mr_bal_exec_translate_reclaim_stop(int64_t reclaim_stop)
{
    /* Boundary translation between the reclaim runner's MR_BAL_STOP_* and this
     * executor's MR_BAL_EXEC_STOP_* vocabulary. The two enums grew
     * independently and collide on numbers (reclaim 3/4 are
     * unsupported/error; exec 3/4 are error/budget_met), so the mapping is an
     * explicit per-value table, never arithmetic. The shared prefix 0,1,2,5,6
     * keeps its number; reclaim 3 gets its own exec name because "this kernel
     * does not support memory.reclaim" is a different answer from "the kernel
     * returned an error"; reclaim 7..14 map one-to-one onto the exec values
     * appended with them; anything unknown becomes UNKNOWN, never a guess. */
    switch (reclaim_stop) {
    case MR_BAL_STOP_NONE: return MR_BAL_EXEC_STOP_NONE;
    case MR_BAL_STOP_NO_COLD_PAGES: return MR_BAL_EXEC_STOP_NO_COLD_PAGES;
    case MR_BAL_STOP_STALL_RISING: return MR_BAL_EXEC_STOP_STALL;
    case MR_BAL_STOP_UNSUPPORTED: return MR_BAL_EXEC_STOP_UNSUPPORTED;
    case MR_BAL_STOP_ERROR: return MR_BAL_EXEC_STOP_ERROR;
    case MR_BAL_STOP_REFAULT: return MR_BAL_EXEC_STOP_REFAULT;
    case MR_BAL_STOP_LOW_YIELD: return MR_BAL_EXEC_STOP_LOW_YIELD;
    case MR_BAL_STOP_GLOBAL_PSI_ABSOLUTE:
        return MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE;
    case MR_BAL_STOP_LOCAL_PSI_UNAVAILABLE:
        return MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE;
    case MR_BAL_STOP_ZRAM_COST: return MR_BAL_EXEC_STOP_ZRAM_COST;
    case MR_BAL_STOP_SWAP_IO: return MR_BAL_EXEC_STOP_SWAP_IO;
    case MR_BAL_STOP_MEASUREMENT_UNAVAILABLE:
        return MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE;
    case MR_BAL_STOP_EAGAIN_ASK_UNMET:
        return MR_BAL_EXEC_STOP_EAGAIN_ASK_UNMET;
    case MR_BAL_STOP_EAGAIN_PARTIAL_RECLAIMED:
        return MR_BAL_EXEC_STOP_EAGAIN_PARTIAL_RECLAIMED;
    case MR_BAL_STOP_EAGAIN_UNVERIFIABLE:
        return MR_BAL_EXEC_STOP_EAGAIN_UNVERIFIABLE;
    default: return MR_BAL_EXEC_STOP_UNKNOWN;
    }
}

int64_t mr_bal_exec_run_on_fd(int fd, const struct mr_bal_run_config *config,
                              struct mr_bal_exec_result *out)
{
    if (config == NULL || out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->status = MR_BAL_EXEC_BAD_REQUEST;
    out->scope_current_before = -1;
    out->scope_current_after = -1;
    out->scope_anon_before = -1;
    out->scope_anon_after = -1;
    out->scope_file_before = -1;
    out->scope_file_after = -1;
    out->available_before = -1;
    out->available_after = -1;
    out->peak_gain_bytes = -1;
    out->settled_gain_bytes = -1;
    out->zram_delta_compressed_bytes = -1;
    out->zram_delta_used_bytes = -1;
    out->psi_before_centi = -1;
    out->psi_after_centi = -1;
    out->psi_peak_centi = -1;
    out->settle_ms = 0;
    out->guard_refault_delta_bytes = -1;
    out->guard_refault_total_bytes = -1;
    out->guard_yield_centi = -1;
    if (fd < 0 || config->budget_bytes == 0) return -1;

    /* Snapshot BEFORE the first probe, so nothing a probe does can hide in the
     * delta. This ordering was a real bug once: a run reported file pages
     * dropping while claiming nothing had been accepted. */
    out->scope_file_before = mr_bal_exec_session_file_bytes(fd);
    /* Same three deltas as mr_bal_exec_run(). This entry point takes a
     * mr_bal_run_config, which has no settle field, so it measures the
     * transient only and leaves settled_gain_bytes at -1 (not measured)
     * rather than 0 (measured nothing). */
    out->available_before = mr_exec_meminfo_bytes("MemAvailable");
    out->psi_before_centi = (int64_t)read_psi_some_centi();
    int64_t zram_orig_before = -1, zram_compr_before = -1, zram_used_before = -1;
    (void)mr_exec_zram_read(&zram_orig_before, &zram_compr_before,
                            &zram_used_before);
    int64_t avail_peak = out->available_before;

    struct mr_bal_run_result run;
    if (mr_bal_reclaim_run(fd, config, &run) != 0) return -1;
    out->scope_file_after = mr_bal_exec_session_file_bytes(fd);

    {
        int64_t a = mr_exec_meminfo_bytes("MemAvailable");
        if (a > avail_peak) avail_peak = a;
        out->available_after = a;
    }
    out->psi_after_centi = (int64_t)read_psi_some_centi();
    out->psi_peak_centi = out->psi_after_centi > out->psi_before_centi
                              ? out->psi_after_centi : out->psi_before_centi;
    {
        int64_t zram_orig_after = -1, zram_compr_after = -1, zram_used_after = -1;
        (void)mr_exec_zram_read(&zram_orig_after, &zram_compr_after,
                                &zram_used_after);
        out->zram_delta_compressed_bytes =
            mr_exec_zram_delta(zram_compr_after, zram_compr_before);
        out->zram_delta_used_bytes =
            mr_exec_zram_delta(zram_used_after, zram_used_before);
    }
    if (out->available_before >= 0 && avail_peak >= 0)
        out->peak_gain_bytes = avail_peak - out->available_before;
    /* settled_gain_bytes stays -1 here. This entry point has no settle window,
     * and the comment above the run is the contract: a delta read immediately
     * after the writes is the transient, not the steady state. Publishing it
     * under the settled name is exactly the peak-as-result mistake the three
     * deltas exist to prevent. */

    out->requested_bytes = run.requested_bytes;
    out->accepted_bytes = run.accepted_bytes;
    out->batches_attempted = run.batches_attempted;
    out->batches_accepted = run.batches_accepted;
    out->batches_rejected = run.batches_rejected;
    out->observed_on_reject_bytes = 0;
    out->error_code = run.error_code;
    /* run.stop_reason speaks the reclaim vocabulary (MR_BAL_STOP_*, see
     * native/balance_reclaim.h); this result and everything above it — GUI
     * tables, ZM text, tests — speak MR_BAL_EXEC_STOP_*. The raw numbers
     * collide (reclaim error 4 vs exec budget_met 4), so the boundary
     * translates by name instead of copying the value through. */
    out->stop_reason = mr_bal_exec_translate_reclaim_stop(run.stop_reason);
    out->status = run.status == 0 ? MR_BAL_EXEC_OK
                : (run.batches_accepted > 0 ? MR_BAL_EXEC_PARTIAL : MR_BAL_EXEC_REFUSED);
    return 0;
}

int mr_bal_exec_run(int scope_fd, const struct mr_bal_exec_config *config,
                    struct mr_bal_exec_result *out)
{
    if (config == NULL || out == NULL) return -1;
    memset(out, 0, sizeof(*out));
    out->status = MR_BAL_EXEC_BAD_REQUEST;
    out->scope_current_before = -1;
    out->scope_current_after = -1;
    out->scope_anon_before = -1;
    out->scope_anon_after = -1;
    out->scope_file_before = -1;
    out->scope_file_after = -1;
    out->available_before = -1;
    out->available_after = -1;
    out->peak_gain_bytes = -1;
    out->settled_gain_bytes = -1;
    out->zram_delta_compressed_bytes = -1;
    out->zram_delta_used_bytes = -1;
    out->psi_before_centi = -1;
    out->psi_after_centi = -1;
    out->psi_peak_centi = -1;
    out->settle_ms = 0;
    out->guard_refault_delta_bytes = -1;
    out->guard_refault_total_bytes = -1;
    out->guard_yield_centi = -1;
    if (scope_fd < 0 || config->budget_bytes == 0 || config->batch_bytes == 0 ||
        config->batch_bytes > config->budget_bytes || config->max_batches == 0) {
        return 0;
    }

    /* Snapshot BEFORE the probe: the probe writes a zero-byte request, and on
     * this kernel that is a no-op, but measuring after it meant any reclaim a
     * kernel did perform during the probe was invisible in the deltas and made
     * the run look like it had changed nothing. Observed live: cgroup
     * file 151552 -> 4096 bytes while the result reported accepted=0. */
    snapshot_scope(scope_fd, &out->scope_current_before,
                   &out->scope_anon_before, &out->scope_file_before);

    /* Baseline for the three honest deltas. Taken before the probe for the
     * same reason the cgroup snapshot is: the probe writes a zero-byte
     * request, and anything the kernel does during it must not be invisible. */
    out->available_before = mr_exec_meminfo_bytes("MemAvailable");
    out->psi_before_centi = (int64_t)read_psi_some_centi();
    int64_t zram_orig_before = -1, zram_compr_before = -1, zram_used_before = -1;
    (void)mr_exec_zram_read(&zram_orig_before, &zram_compr_before,
                            &zram_used_before);
    int64_t avail_peak = out->available_before;
    int64_t psi_peak = out->psi_before_centi;

    int64_t probe = mr_bal_exec_probe(scope_fd, config->expected_uid);
    if (probe != MR_BAL_EXEC_OK) {
        out->status = probe;
        out->stop_reason = MR_BAL_EXEC_STOP_ERROR;
        return 0;
    }

    uint64_t remaining = config->budget_bytes;
    int stopped = 0;
    int64_t stop_reason = MR_BAL_EXEC_STOP_NONE;

    for (uint32_t batch = 0; batch < config->max_batches && remaining > 0; batch++) {
        if (stopped) break;
        uint64_t size = remaining < config->batch_bytes ? remaining : config->batch_bytes;

        if (config->psi_stop_centi > 0 &&
            read_psi_some_centi() >= config->psi_stop_centi) {
            stopped = 1;
            stop_reason = MR_BAL_EXEC_STOP_STALL;
            break;
        }
        int64_t file_now = -1;
        if (read_scope_stat(scope_fd, "file", &file_now) == 0 && file_now == 0) {
            stopped = 1;
            stop_reason = MR_BAL_EXEC_STOP_NO_COLD_PAGES;
            break;
        }

        out->batches_attempted++;
        out->requested_bytes += size;

        /* Measure before and after every batch, because the kernel's answer
         * and the kernel's effect are not the same thing. Measured on this
         * host: a 32 MiB swappiness=0 request returned EAGAIN *and* reclaimed
         * 4 MiB of file pages. Treating EAGAIN as "nothing happened" undersold
         * every run; treating a 0 return as "the full request was taken" would
         * overstate it. Only the scope's own counters are evidence. */
        int64_t file_before = -1;
        int64_t current_before = -1;
        int64_t refault_before = scope_refault_bytes(scope_fd);
        (void)read_scope_stat(scope_fd, "file", &file_before);
        (void)read_scope_number(scope_fd, "memory.current", &current_before);

        uint32_t batch_errno = 0;
        int call_ok = reclaim_batch(scope_fd, size, &batch_errno) == 0;

        int64_t file_after = -1;
        int64_t current_after = -1;
        int64_t refault_after = scope_refault_bytes(scope_fd);
        (void)read_scope_stat(scope_fd, "file", &file_after);
        (void)read_scope_number(scope_fd, "memory.current", &current_after);

        uint64_t took = 0;
        if (current_before >= 0 && current_after >= 0 && current_after < current_before)
            took = (uint64_t)(current_before - current_after);

        /* ---- D2 guard transcript: what this batch cost and moved ----
         * Refault: a page reclaimed and faulted straight back is direct
         * evidence the batch cost the user something. Unmonitored stays -1. */
        int64_t refault_delta = -1;
        if (refault_before >= 0 && refault_after >= 0)
            refault_delta = refault_after > refault_before
                                ? refault_after - refault_before : 0;
        if (refault_delta >= 0) {
            out->guard_refault_delta_bytes = refault_delta;
            out->guard_refault_total_bytes =
                out->guard_refault_total_bytes < 0
                    ? refault_delta : out->guard_refault_total_bytes + refault_delta;
        }
        /* Yield: what the batch moved as a share of what it requested. Only
         * meaningful for a batch the kernel answered; a rejected one is
         * already a stop downstream. */
        int64_t yield_centi = -1;
        if (call_ok && size > 0)
            yield_centi = (int64_t)((took < size ? took : size) * 10000ull / size);
        if (yield_centi >= 0) out->guard_yield_centi = yield_centi;

        /* Sample the transient right after each write. Recorded, never
         * reported as the result: on this host an idle control run that writes
         * nothing produces peaks of the same size (see the header note on
         * peak_gain_bytes). */
        uint32_t psi_now = 0;
        {
            int64_t a = mr_exec_meminfo_bytes("MemAvailable");
            if (a > avail_peak) avail_peak = a;
            psi_now = read_psi_some_centi();
            int64_t pu = (int64_t)psi_now;
            if (pu > psi_peak) psi_peak = pu;
        }

        if (call_ok) {
            out->batches_accepted++;
            /* The bytes the kernel took, capped by what was asked for: a
             * concurrent allocation can shrink the scope for reasons that are
             * not our request. */
            out->accepted_bytes += took < size ? took : size;
            remaining -= took < size ? took : size;
            if (remaining == 0) {
                stop_reason = MR_BAL_EXEC_STOP_BUDGET_MET;
                break;
            }
            /* ---- D2 three-signal review of the completed batch ----
             * Precedence mirrors the adaptive review in balance_reclaim.c /
             * mr_pol_adaptive_review(): pressure first, then refault, then
             * yield. Every one of these is a STOP; none ever widens the run.
             * The kernel-answer handling below (EAGAIN, other errnos) keeps
             * its existing semantics untouched, as do the scope/ownership
             * gates above — the guard only ends a run sooner, never starts
             * one, never enlarges a request. */
            if (config->psi_stop_centi > 0 && psi_now >= config->psi_stop_centi) {
                stopped = 1;
                stop_reason = MR_BAL_EXEC_STOP_STALL;
                break;
            }
            if (config->refault_limit_bytes > 0 && refault_delta >= 0 &&
                (uint64_t)refault_delta > config->refault_limit_bytes) {
                stopped = 1;
                stop_reason = MR_BAL_EXEC_STOP_REFAULT;
                break;
            }
            if (config->min_yield_centi > 0 && yield_centi >= 0 &&
                (uint64_t)yield_centi < (uint64_t)config->min_yield_centi) {
                stopped = 1;
                stop_reason = MR_BAL_EXEC_STOP_LOW_YIELD;
                break;
            }
            continue;
        }

        /* A rejected batch may still have reclaimed something (EAGAIN does).
         * That is counted as observed, not as accepted. */
        out->batches_rejected++;
        if (out->error_code == 0) out->error_code = (int32_t)batch_errno;
        out->observed_on_reject_bytes += took;
        if (batch_errno == (uint32_t)EAGAIN) {
            stopped = 1;
            stop_reason = took > 0 ? MR_BAL_EXEC_STOP_BUDGET_MET
                                   : MR_BAL_EXEC_STOP_NO_COLD_PAGES;
            break;
        }
        stopped = 1;
        stop_reason = MR_BAL_EXEC_STOP_ERROR;
        break;
    }

    snapshot_scope(scope_fd, &out->scope_current_after,
                   &out->scope_anon_after, &out->scope_file_after);
    out->stop_reason = stop_reason;

    /* ---- settle the three honest deltas ----
     *
     * The scope's own file/anon counters above say what happened inside the
     * cgroup. These say what the machine has afterwards, which is the only
     * thing a user can spend. They are allowed to disagree, and when they do
     * both are still reported. */
    if (config->settle_ms > 0) {
        int64_t deadline = (int64_t)time(NULL) * 1000 + config->settle_ms;
        for (;;) {
            int64_t a = mr_exec_meminfo_bytes("MemAvailable");
            if (a > avail_peak) avail_peak = a;
            int64_t pu = (int64_t)read_psi_some_centi();
            if (pu > psi_peak) psi_peak = pu;
            int64_t now = (int64_t)time(NULL) * 1000;
            if (now >= deadline) break;
            int64_t left = deadline - now;
            struct timespec ts = { .tv_sec = left / 1000,
                                   .tv_nsec = (left % 1000) * 1000000L };
            (void)nanosleep(&ts, NULL);
        }
        out->settle_ms = config->settle_ms;
    }

    out->available_after = mr_exec_meminfo_bytes("MemAvailable");
    out->psi_after_centi = (int64_t)read_psi_some_centi();
    if (out->psi_after_centi > psi_peak) psi_peak = out->psi_after_centi;
    out->psi_peak_centi = psi_peak;

    int64_t zram_orig_after = -1, zram_compr_after = -1, zram_used_after = -1;
    (void)mr_exec_zram_read(&zram_orig_after, &zram_compr_after,
                            &zram_used_after);

    if (out->available_before >= 0 && avail_peak >= 0)
        out->peak_gain_bytes = avail_peak - out->available_before;
    if (out->available_before >= 0 && out->available_after >= 0)
        out->settled_gain_bytes = out->available_after - out->available_before;
    out->zram_delta_compressed_bytes =
        mr_exec_zram_delta(zram_compr_after, zram_compr_before);
    out->zram_delta_used_bytes =
        mr_exec_zram_delta(zram_used_after, zram_used_before);

    if (out->batches_accepted == 0) out->status = MR_BAL_EXEC_STOPPED;
    else if (stopped) out->status = MR_BAL_EXEC_PARTIAL;
    else out->status = MR_BAL_EXEC_OK;
    return 0;
}

const char *mr_bal_exec_status_name(int64_t status)
{
    switch (status) {
    case MR_BAL_EXEC_OK: return "ok";
    case MR_BAL_EXEC_PARTIAL: return "partial";
    case MR_BAL_EXEC_STOPPED: return "stopped";
    case MR_BAL_EXEC_REFUSED: return "refused";
    case MR_BAL_EXEC_NOT_DELEGATED: return "not_delegated";
    case MR_BAL_EXEC_WRONG_OWNER: return "wrong_owner";
    case MR_BAL_EXEC_BAD_REQUEST: return "bad_request";
    default: return "invalid";
    }
}

const char *mr_bal_exec_stop_name(int64_t stop)
{
    switch (stop) {
    case MR_BAL_EXEC_STOP_NONE: return "none";
    case MR_BAL_EXEC_STOP_NO_COLD_PAGES: return "no_cold_pages";
    case MR_BAL_EXEC_STOP_STALL: return "stall";
    case MR_BAL_EXEC_STOP_ERROR: return "error";
    case MR_BAL_EXEC_STOP_BUDGET_MET: return "budget_met";
    case MR_BAL_EXEC_STOP_REFAULT: return "refault";
    case MR_BAL_EXEC_STOP_LOW_YIELD: return "low_yield";
    case MR_BAL_EXEC_STOP_UNSUPPORTED: return "unsupported";
    case MR_BAL_EXEC_STOP_GLOBAL_PSI_ABSOLUTE: return "global_psi_absolute";
    case MR_BAL_EXEC_STOP_LOCAL_PSI_UNAVAILABLE:
        return "local_psi_unavailable";
    case MR_BAL_EXEC_STOP_ZRAM_COST: return "zram_cost";
    case MR_BAL_EXEC_STOP_SWAP_IO: return "swap_io";
    case MR_BAL_EXEC_STOP_MEASUREMENT_UNAVAILABLE:
        return "measurement_unavailable";
    case MR_BAL_EXEC_STOP_EAGAIN_ASK_UNMET: return "eagain_ask_unmet";
    case MR_BAL_EXEC_STOP_EAGAIN_PARTIAL_RECLAIMED:
        return "eagain_partial_reclaimed";
    case MR_BAL_EXEC_STOP_EAGAIN_UNVERIFIABLE: return "eagain_unverifiable";
    case MR_BAL_EXEC_STOP_UNKNOWN: return "unknown";
    default: return "invalid";
    }
}

/* ---- scope discovery --------------------------------------------------- */

/* Fixed-size table so the bridge can address entries by index. 64 app scopes
 * is far more than a desktop session normally has and keeps the table small. */
#define MAX_LISTED_SCOPES 64

static char listed_names[MAX_LISTED_SCOPES][MR_BAL_SCOPE_NAME_MAX];
static int listed_count;

/* `app-<desktop-id>-<pid>.scope` -> `<desktop-id>`. Anything that does not
 * match that shape is returned unchanged minus the .scope suffix, because
 * inventing a prettier name for an unknown shape is how a UI lies.
 *
 * systemd escapes characters that are special in unit names, so a desktop id
 * containing a dash arrives as `\x2d`. That escape is decoded here, because a
 * user reading "deepseek\x2dai\x2ddsh\x2ddesktop" would have no idea what app
 * that is. */
static void decode_unit_escapes(const char *src, size_t length, char *out, size_t cap)
{
    size_t written = 0;
    for (size_t i = 0; i < length && written + 1 < cap; i++) {
        if (src[i] == '\\' && i + 3 < length && src[i + 1] == 'x') {
            int hi = 0, lo = 0;
            char a = src[i + 2], b = src[i + 3];
            hi = (a >= '0' && a <= '9') ? a - '0'
                 : (a >= 'a' && a <= 'f') ? a - 'a' + 10
                 : (a >= 'A' && a <= 'F') ? a - 'A' + 10 : -1;
            lo = (b >= '0' && b <= '9') ? b - '0'
                 : (b >= 'a' && b <= 'f') ? b - 'a' + 10
                 : (b >= 'A' && b <= 'F') ? b - 'A' + 10 : -1;
            if (hi >= 0 && lo >= 0) {
                out[written++] = (char)(hi * 16 + lo);
                i += 3;
                continue;
            }
        }
        out[written++] = src[i];
    }
    out[written] = '\0';
}

const char *mr_bal_exec_app_label(const char *scope_name)
{
    static char label[MR_BAL_SCOPE_NAME_MAX];
    label[0] = '\0';
    if (scope_name == NULL || scope_name[0] == '\0') return label;
    const char *start = scope_name;
    if (strncmp(start, "app-", 4) == 0) start += 4;
    size_t length = strlen(start);
    if (length > 6 && strcmp(start + length - 6, ".scope") == 0) length -= 6;
    /* Strip the trailing -<pid>, which is all digits after the last dash. */
    size_t cut = length;
    size_t i = length;
    while (i > 0 && start[i - 1] >= '0' && start[i - 1] <= '9') i--;
    if (i > 0 && i < length && start[i - 1] == '-') cut = i - 1;
    if (cut == 0) return label;
    decode_unit_escapes(start, cut, label, sizeof(label));
    return label;
}

int64_t mr_bal_exec_list_scopes(const char *scope_root, uint32_t expected_uid,
                                char *names, uint32_t cap)
{
    listed_count = 0;
    if (scope_root == NULL || names == NULL || cap == 0) return 0;

    int root_fd = open(scope_root, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (root_fd < 0) return 0;
    int dir_fd = dup(root_fd);
    if (dir_fd < 0) {
        (void)close(root_fd);
        return 0;
    }
    DIR *dir = fdopendir(dir_fd);
    if (dir == NULL) {
        (void)close(dir_fd);
        (void)close(root_fd);
        return 0;
    }

    uint32_t written = 0;
    struct dirent *entry;
    while ((entry = readdir(dir)) != NULL) {
        if (listed_count >= MAX_LISTED_SCOPES || written >= cap) break;
        size_t name_length = strlen(entry->d_name);
        if (name_length == 0 || name_length >= MR_BAL_SCOPE_NAME_MAX) continue;
        if (name_length < 6 || strcmp(entry->d_name + name_length - 6, ".scope") != 0)
            continue;
        /* Only desktop app scopes. `dsh-subprocess-*` is this harness's own
         * plumbing: offering it as an "application to release" would be an
         * unfamiliar name the user never chose. */
        if (strncmp(entry->d_name, "app-", 4) != 0) continue;

        struct stat info;
        if (fstatat(root_fd, entry->d_name, &info, AT_SYMLINK_NOFOLLOW) != 0) continue;
        if (!S_ISDIR(info.st_mode)) continue;
        if ((uint32_t)info.st_uid != expected_uid) continue;

        /* The control file must exist and belong to the same uid; a scope
         * without one cannot be reclaimed in, and offering it would be a
         * promise the run then breaks. */
        char relative[MR_BAL_SCOPE_NAME_MAX + 16];
        int needed = snprintf(relative, sizeof(relative), "%s/%s",
                              entry->d_name, RECLAIM_FILE);
        if (needed <= 0 || (size_t)needed >= sizeof(relative)) continue;
        struct stat control_info;
        if (fstatat(root_fd, relative, &control_info, AT_SYMLINK_NOFOLLOW) != 0) continue;
        if (!S_ISREG(control_info.st_mode)) continue;
        if ((uint32_t)control_info.st_uid != expected_uid) continue;

        memcpy(listed_names[listed_count], entry->d_name, name_length + 1);
        written += (uint32_t)name_length + 1;
        listed_count++;
    }
    (void)closedir(dir);
    (void)close(root_fd);

    /* Copy into the caller's flat buffer, NUL-separated. */
    uint32_t offset = 0;
    for (int i = 0; i < listed_count && offset < cap; i++) {
        size_t length = strlen(listed_names[i]) + 1;
        if (offset + length > cap) break;
        memcpy(names + offset, listed_names[i], length);
        offset += (uint32_t)length;
    }
    return listed_count;
}

const char *mr_bal_exec_scope_name(int64_t index)
{
    if (index < 0 || index >= listed_count) return "";
    return listed_names[index];
}

/* ---- R17: recursive leaf-scope discovery -------------------------------
 *
 * The original list only looked at direct app-*.scope children of app.slice.
 * Real desktops also put applications under app-graphical.slice and under
 * per-application slices (memguard-*.slice), and those are exactly the
 * scopes a user expects a memory cleaner to see.  This walker returns leaf
 * cgroups only (no child cgroups), so a parent slice and its children are
 * never both offered and never double-counted.  The caller's own cgroup and
 * the harness plumbing are excluded: a cleaner must not reclaim the memory
 * of the process running it.
 */
#define MAX_TREE_SCOPES 128
#define MR_BAL_TREE_NAME_MAX 256

static char tree_names[MAX_TREE_SCOPES][MR_BAL_TREE_NAME_MAX];
static int tree_count;

static int tree_name_cmp(const void *a, const void *b)
{
    return strcmp((const char *)a, (const char *)b);
}

static int read_self_cgroup_rel(char *out, size_t cap)
{
    if (out == NULL || cap == 0) return -1;
    out[0] = '\0';
    FILE *fp = fopen("/proc/self/cgroup", "r");
    if (fp == NULL) return -1;
    char line[1024];
    while (fgets(line, sizeof(line), fp) != NULL) {
        if (strncmp(line, "0::", 3) != 0) continue;
        char *nl = strchr(line, '\n');
        if (nl != NULL) *nl = '\0';
        const char *rel = line + 3;
        const char *marker = strstr(rel, "/app.slice/");
        if (marker != NULL) rel = marker + strlen("/app.slice/");
        else if (rel[0] == '/') rel++;
        size_t rel_len = strlen(rel);
        if (rel_len >= cap) rel_len = cap - 1;
        memcpy(out, rel, rel_len);
        out[rel_len] = '\0';
        break;
    }
    (void)fclose(fp);
    return out[0] ? 0 : -1;
}

static int tree_has_child_cgroup(const char *dir_path)
{
    DIR *d = opendir(dir_path);
    if (d == NULL) return 0;
    struct dirent *e;
    int found = 0;
    while ((e = readdir(d)) != NULL) {
        if (e->d_name[0] == '.') continue;
        char child[PATH_MAX];
        if (snprintf(child, sizeof(child), "%s/%s", dir_path, e->d_name) >=
            (int)sizeof(child))
            continue;
        struct stat st;
        if (lstat(child, &st) != 0 || !S_ISDIR(st.st_mode)) continue;
        char probe[PATH_MAX];
        if (snprintf(probe, sizeof(probe), "%s/memory.current", child) >=
            (int)sizeof(probe))
            continue;
        if (access(probe, F_OK) == 0) { found = 1; break; }
    }
    (void)closedir(d);
    return found;
}

static void tree_walk(const char *root, const char *rel, uint32_t uid,
                      const char *self_rel, int depth)
{
    if (depth > 4 || tree_count >= MAX_TREE_SCOPES) return;
    char dir_path[PATH_MAX];
    if (rel[0] == '\0')
        snprintf(dir_path, sizeof(dir_path), "%s", root);
    else
        snprintf(dir_path, sizeof(dir_path), "%s/%s", root, rel);
    DIR *d = opendir(dir_path);
    if (d == NULL) return;
    struct dirent *e;
    while ((e = readdir(d)) != NULL && tree_count < MAX_TREE_SCOPES) {
        if (e->d_name[0] == '.') continue;
        if (strncmp(e->d_name, "dsh-", 4) == 0) continue;
        if (strncmp(e->d_name, "mrl-", 4) == 0) continue;
        if (strncmp(e->d_name, "app-r9-", 7) == 0) continue;
        char child_rel[MR_BAL_TREE_NAME_MAX];
        size_t rel_len = strlen(rel);
        size_t name_len = strlen(e->d_name);
        if (rel_len == 0) {
            if (name_len >= sizeof(child_rel)) continue;
            memcpy(child_rel, e->d_name, name_len + 1);
        } else {
            if (rel_len + 1 + name_len >= sizeof(child_rel)) continue;
            memcpy(child_rel, rel, rel_len);
            child_rel[rel_len] = '/';
            memcpy(child_rel + rel_len + 1, e->d_name, name_len + 1);
        }
        if (self_rel != NULL && self_rel[0] != '\0' &&
            strcmp(child_rel, self_rel) == 0)
            continue;
        char child_path[PATH_MAX];
        if (snprintf(child_path, sizeof(child_path), "%s/%s", root, child_rel) >=
            (int)sizeof(child_path))
            continue;
        struct stat st;
        if (lstat(child_path, &st) != 0 || !S_ISDIR(st.st_mode)) continue;
        if ((uint32_t)st.st_uid != uid) continue;
        char reclaim[PATH_MAX];
        if (snprintf(reclaim, sizeof(reclaim), "%s/memory.reclaim", child_path) >=
            (int)sizeof(reclaim))
            continue;
        struct stat rst;
        int has_reclaim = (lstat(reclaim, &rst) == 0 &&
                           S_ISREG(rst.st_mode) &&
                           (uint32_t)rst.st_uid == uid);
        int has_child = tree_has_child_cgroup(child_path);
        if (has_reclaim && !has_child) {
            snprintf(tree_names[tree_count], MR_BAL_TREE_NAME_MAX, "%s",
                     child_rel);
            tree_count++;
        } else if (has_child) {
            tree_walk(root, child_rel, uid, self_rel, depth + 1);
        }
    }
    (void)closedir(d);
}

int64_t mr_bal_exec_list_scopes_tree(const char *scope_root,
                                     uint32_t expected_uid,
                                     char *names, uint32_t cap)
{
    tree_count = 0;
    if (scope_root == NULL || names == NULL || cap == 0) return 0;
    char self_rel[MR_BAL_TREE_NAME_MAX];
    self_rel[0] = '\0';
    (void)read_self_cgroup_rel(self_rel, sizeof(self_rel));
    tree_walk(scope_root, "", expected_uid, self_rel, 0);
    if (tree_count > 1)
        qsort(tree_names, (size_t)tree_count, sizeof(tree_names[0]),
              tree_name_cmp);
    uint32_t offset = 0;
    for (int i = 0; i < tree_count && offset < cap; i++) {
        size_t length = strlen(tree_names[i]) + 1;
        if (offset + length > cap) break;
        memcpy(names + offset, tree_names[i], length);
        offset += (uint32_t)length;
    }
    return tree_count;
}

const char *mr_bal_exec_tree_scope_name(int64_t index)
{
    if (index < 0 || index >= tree_count) return "";
    return tree_names[index];
}

int mr_bal_exec_open_scope_rel(const char *scope_root, const char *rel)
{
    if (scope_root == NULL || rel == NULL || rel[0] == '\0' ||
        rel[0] == '/') {
        errno = EINVAL;
        return -1;
    }
    int fd = open(scope_root, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return -1;
    const char *p = rel;
    while (*p != '\0') {
        const char *slash = strchr(p, '/');
        size_t len = slash ? (size_t)(slash - p) : strlen(p);
        if (len == 0 || (len == 2 && p[0] == '.' && p[1] == '.')) {
            (void)close(fd);
            errno = EINVAL;
            return -1;
        }
        char component[MR_BAL_TREE_NAME_MAX];
        if (len >= sizeof(component)) {
            (void)close(fd);
            errno = ENAMETOOLONG;
            return -1;
        }
        memcpy(component, p, len);
        component[len] = '\0';
        int next = openat(fd, component,
                          O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
        int saved = errno;
        (void)close(fd);
        if (next < 0) { errno = saved; return -1; }
        fd = next;
        if (slash == NULL) break;
        p = slash + 1;
    }
    return fd;
}
