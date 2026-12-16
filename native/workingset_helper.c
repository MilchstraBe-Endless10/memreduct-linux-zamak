/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * workingset_helper — implementation of native/workingset_helper.h.
 *
 * WHAT THIS FILE IS
 * -----------------
 * The core of the Q18-C anonymous-page reclaim helper. It validates a frozen
 * request struct, re-derives every identity claim from the kernel itself
 * (TOCTOU five-step review), enforces budgets and four pressure gates, and
 * only then issues process_madvise(MADV_PAGEOUT) batches against the mapping
 * ranges it re-computed itself.
 *
 * WHAT THIS FILE MUST NEVER BECOME
 * --------------------------------
 *   - It never writes anything: the only kernel-facing write is the
 *     process_madvise syscall itself. Every open below is read-only; there is
 *     no write-capable open anywhere in this file, no path mutation, no
 *     spawn, no signal.
 *   - It never trusts the caller's strings: no path, no executable name, no
 *     cgroup path is accepted. The caller supplies digests and a scope NAME,
 *     and the helper re-derives the truth from its own proc/sys roots.
 *   - It never silently truncates a budget: a request above the hard ceiling
 *     is refused, not reduced.
 *
 * The SCOPE action is validated but never executed in this tree: its cgroup
 * memory.reclaim write channel would require a write-capable open, which the
 * zero-write discipline above forbids, and installing/enabling it needs the
 * per-item approvals listed in design doc §9. A structurally valid SCOPE
 * request therefore gets MR_WS_NOT_DELEGATED, which is exactly what "the
 * reclaim channel is not delegated to this helper" means.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <unistd.h>

#include "workingset_helper.h"
#include "crossproc_protection.h"

/* The installer and the GUI preflight scan this binary for the exact protocol
 * marker. External linkage keeps the constant in .rodata even though nothing
 * in this tree reads it; the protocol channel itself is binary, so the
 * marker cannot be emitted on stdout the way the crossproc helper's
 * protocol_marker= line is. */
const char mr_workingset_protocol_marker[] = MR_WORKINGSET_PROTOCOL_MARKER;

#ifndef __NR_pidfd_open
#  if defined(__x86_64__)
#    define __NR_pidfd_open 434
#  elif defined(__aarch64__)
#    define __NR_pidfd_open 434
#  else
#    define __NR_pidfd_open (-1)
#  endif
#endif

#ifndef __NR_process_madvise
#  if defined(__x86_64__) || defined(__aarch64__)
#    define __NR_process_madvise 440
#  else
#    define __NR_process_madvise (-1)
#  endif
#endif

#ifndef MADV_PAGEOUT
#  define MADV_PAGEOUT 21
#endif

/* PSI stop threshold in centi-percentage (1000 = 10%). Design doc §6 hoped to
 * carry this in the request, but the frozen contract struct has no such field,
 * and the contract may not be changed by the implementation. It stays a
 * compile-time constant the caller cannot raise. */
#define MR_WS_PSI_STOP_CENTI 1000u

/* zram near-full ratio, as an exact fraction 9/10 = 90%. Compared with 64-bit
 * integer multiplication so there is no floating point on the gate path. */
#define MR_WS_ZRAM_FULL_NUM 9u
#define MR_WS_ZRAM_FULL_DEN 10u

/* Line buffers. /proc/<pid>/maps for the largest plausible single-process
 * workingset fits easily; the digest scan refuses longer files rather than
 * growing without bound. */
#define MR_WS_TEXT_MAX 262144u
#define MR_WS_PATH_MAX 4096u

/* ---------------------------------------------------------------------------
 * Test-only injection points. The production build contains none of this: no
 * environment override, no hook variable, no backend trampoline. The proc/sys
 * roots follow the crossproc_plan.c pattern exactly: only an absolute path is
 * accepted, anything else silently falls back to the real root.
 * ------------------------------------------------------------------------- */
static const char *proc_root(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv("MEMREDUCT_TEST_PROC_ROOT");
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return "/proc";
}

static const char *sys_root(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv("MEMREDUCT_TEST_SYS_ROOT");
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return "/sys";
}

#ifdef MEMREDUCT_TESTING
typedef int (*mr_ws_pidfd_hook)(int64_t pid);
static mr_ws_pidfd_hook test_pidfd_hook;

typedef long (*mr_ws_madvise_backend)(int pidfd, struct iovec *iov, size_t vlen,
                                      int advice, unsigned int flags);
static mr_ws_madvise_backend test_madvise_backend;
static int test_madvise_errno;

void mr_workingset_set_pidfd_hook(mr_ws_pidfd_hook hook)
{
    test_pidfd_hook = hook;
}

void mr_workingset_set_madvise_backend(mr_ws_madvise_backend backend)
{
    test_madvise_backend = backend;
}

void mr_workingset_test_set_madvise_errno(int value)
{
    test_madvise_errno = value;
}
#endif

static int open_pidfd(int64_t pid)
{
#ifdef MEMREDUCT_TESTING
    if (test_pidfd_hook != NULL) {
        return test_pidfd_hook(pid);
    }
#endif
#if __NR_pidfd_open < 0
    (void)pid;
    errno = ENOSYS;
    return -1;
#else
    return (int)syscall(__NR_pidfd_open, (pid_t)pid, 0u);
#endif
}

static long call_process_madvise(int pidfd, struct iovec *iov, size_t vlen,
                                 int advice, unsigned int flags)
{
#ifdef MEMREDUCT_TESTING
    if (test_madvise_backend != NULL) {
        long covered = test_madvise_backend(pidfd, iov, vlen, advice, flags);
        if (covered < 0 && test_madvise_errno != 0) {
            /* A ctypes backend cannot set the C errno that survives the
             * trampoline (same reason crossproc_advise.c keeps its own
             * channel), so the injected backend reports the errno it wants
             * classified through the test-only setter above. */
            errno = test_madvise_errno;
        }
        return covered;
    }
#endif
#if __NR_process_madvise < 0
    (void)pidfd;
    (void)iov;
    (void)vlen;
    (void)advice;
    (void)flags;
    errno = ENOSYS;
    return -1;
#else
    return syscall(__NR_process_madvise, pidfd, iov, vlen, advice, flags);
#endif
}

/* ---------------------------------------------------------------------------
 * SHA-256 (self-contained, FIPS 180-4). Used for the resolved exe PATH digest:
 * the contract defines exe_digest as "SHA-256 of the resolved exe path", so
 * the digest covers the readlink(2) bytes of /proc/<pid>/exe — never the
 * binary's contents, which the helper must not read.
 * ------------------------------------------------------------------------- */
struct sha256_ctx {
    uint32_t state[8];
    uint64_t bits;
    uint8_t block[64];
    size_t fill;
};

static const uint32_t sha256_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
    0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
    0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
    0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
    0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
    0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
    0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
    0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
    0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static uint32_t sha256_rotr(uint32_t value, unsigned bits)
{
    return (value >> bits) | (value << (32u - bits));
}

static void sha256_init(struct sha256_ctx *ctx)
{
    ctx->state[0] = 0x6a09e667u;
    ctx->state[1] = 0xbb67ae85u;
    ctx->state[2] = 0x3c6ef372u;
    ctx->state[3] = 0xa54ff53au;
    ctx->state[4] = 0x510e527fu;
    ctx->state[5] = 0x9b05688cu;
    ctx->state[6] = 0x1f83d9abu;
    ctx->state[7] = 0x5be0cd19u;
    ctx->bits = 0;
    ctx->fill = 0;
}

static void sha256_compress(struct sha256_ctx *ctx, const uint8_t *block)
{
    uint32_t w[64];
    uint32_t v[8];
    for (size_t t = 0; t < 16u; t++) {
        w[t] = ((uint32_t)block[t * 4u] << 24) |
               ((uint32_t)block[t * 4u + 1u] << 16) |
               ((uint32_t)block[t * 4u + 2u] << 8) |
               (uint32_t)block[t * 4u + 3u];
    }
    for (size_t t = 16u; t < 64u; t++) {
        uint32_t s0 = sha256_rotr(w[t - 15u], 7) ^ sha256_rotr(w[t - 15u], 18) ^ (w[t - 15u] >> 3);
        uint32_t s1 = sha256_rotr(w[t - 2u], 17) ^ sha256_rotr(w[t - 2u], 19) ^ (w[t - 2u] >> 10);
        w[t] = w[t - 16u] + s0 + w[t - 7u] + s1;
    }
    for (size_t i = 0; i < 8u; i++) {
        v[i] = ctx->state[i];
    }
    for (size_t t = 0; t < 64u; t++) {
        uint32_t s1 = sha256_rotr(v[4], 6) ^ sha256_rotr(v[4], 11) ^ sha256_rotr(v[4], 25);
        uint32_t ch = (v[4] & v[5]) ^ ((~v[4]) & v[6]);
        uint32_t temp1 = v[7] + s1 + ch + sha256_k[t] + w[t];
        uint32_t s0 = sha256_rotr(v[0], 2) ^ sha256_rotr(v[0], 13) ^ sha256_rotr(v[0], 22);
        uint32_t maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
        uint32_t temp2 = s0 + maj;
        v[7] = v[6];
        v[6] = v[5];
        v[5] = v[4];
        v[4] = v[3] + temp1;
        v[3] = v[2];
        v[2] = v[1];
        v[1] = v[0];
        v[0] = temp1 + temp2;
    }
    for (size_t i = 0; i < 8u; i++) {
        ctx->state[i] += v[i];
    }
}

static void sha256_update(struct sha256_ctx *ctx, const void *data, size_t len)
{
    const uint8_t *p = (const uint8_t *)data;
    ctx->bits += (uint64_t)len * 8u;
    while (len > 0) {
        size_t take = 64u - ctx->fill;
        if (take > len) {
            take = len;
        }
        memcpy(ctx->block + ctx->fill, p, take);
        ctx->fill += take;
        p += take;
        len -= take;
        if (ctx->fill == 64u) {
            sha256_compress(ctx, ctx->block);
            ctx->fill = 0;
        }
    }
}

static void sha256_final(struct sha256_ctx *ctx, uint8_t out[32])
{
    uint64_t bits = ctx->bits;
    uint8_t pad = 0x80u;
    sha256_update(ctx, &pad, 1u);
    pad = 0x00u;
    while (ctx->fill != 56u) {
        sha256_update(ctx, &pad, 1u);
    }
    uint8_t tail[8];
    for (size_t i = 0; i < 8u; i++) {
        tail[i] = (uint8_t)(bits >> (56u - i * 8u));
    }
    /* The length bytes must not be counted by the update itself. */
    ctx->bits = bits;
    memcpy(ctx->block + ctx->fill, tail, 8u);
    sha256_compress(ctx, ctx->block);
    ctx->fill = 0;
    for (size_t i = 0; i < 8u; i++) {
        out[i * 4u] = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4u + 1u] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4u + 2u] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4u + 3u] = (uint8_t)ctx->state[i];
    }
}

static void sha256_bytes(const void *data, size_t len, uint8_t out[32])
{
    struct sha256_ctx ctx;
    sha256_init(&ctx);
    sha256_update(&ctx, data, len);
    sha256_final(&ctx, out);
}

/* ---------------------------------------------------------------------------
 * FNV-1a 64 — the mapping-digest primitive. The digest covers the eligible
 * mapping ranges (start and end of each), so any change to the set of
 * ranges — a new mapping, an unmapped hole, a grown region — changes it.
 * ------------------------------------------------------------------------- */
#define FNV1A64_OFFSET 14695981039346656037ULL
#define FNV1A64_PRIME 1099511628211ULL

static uint64_t fnv1a64_u64(uint64_t hash, uint64_t value)
{
    for (size_t i = 0; i < 8u; i++) {
        hash ^= (uint8_t)(value >> (i * 8u));
        hash *= FNV1A64_PRIME;
    }
    return hash;
}

/* ---------------------------------------------------------------------------
 * Small procfs readers. Every one opens read-only and never writes.
 * ------------------------------------------------------------------------- */
static int read_text_file(const char *path, char *buffer, size_t size)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd == -1) {
        return -1;
    }
    size_t used = 0;
    for (;;) {
        if (used + 1u >= size) {
            (void)close(fd);
            return -1; /* larger than expected: refuse, do not truncate */
        }
        ssize_t got = read(fd, buffer + used, size - used - 1u);
        if (got == -1) {
            int saved = errno;
            (void)close(fd);
            if (saved == EINTR) {
                continue;
            }
            errno = saved;
            return -1;
        }
        if (got == 0) {
            break;
        }
        used += (size_t)got;
    }
    (void)close(fd);
    buffer[used] = '\0';
    return 0;
}

/* /proc/<pid>/stat field 22 = start_time. comm is wrapped in parentheses and
 * may contain spaces, so field 3 is located with the LAST closing paren; the
 * start_time is the 19th token after it (fields 4..21 are the filler). */
static int read_start_time(const char *root, int64_t pid, int64_t *out)
{
    char path[MR_WS_PATH_MAX];
    char buffer[4096];
    if (snprintf(path, sizeof(path), "%s/%lld/stat", root, (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    char *close_paren = strrchr(buffer, ')');
    if (close_paren == NULL) {
        return -1;
    }
    char *cursor = close_paren + 1;
    /* After the comm's closing paren, field 3 (state) is the first token; the
     * start time is field 22, i.e. token index 19. Collect 20 tokens so the
     * index arithmetic cannot silently read field 21 (off-by-one). */
    const char *fields[20];
    size_t found = 0;
    while (found < 20u) {
        while (*cursor == ' ' || *cursor == '\t') {
            cursor++;
        }
        if (*cursor == '\0' || *cursor == '\n') {
            return -1;
        }
        fields[found++] = cursor;
        while (*cursor != '\0' && *cursor != ' ' && *cursor != '\t' && *cursor != '\n') {
            cursor++;
        }
        if (*cursor == '\0') {
            break;
        }
        *cursor = '\0';
        cursor++;
    }
    if (found < 20u) {
        return -1;
    }
    char *end = NULL;
    long long value = strtoll(fields[19], &end, 10);
    if (end == fields[19] || *end != '\0') {
        return -1;
    }
    *out = value;
    return 0;
}

/* /proc/<pid>/status "Uid:" line: real, effective, saved, fs. Ownership is
 * judged on the real uid, which is what a process owned by the invoking user
 * carries. */
/* R8-R1 (A5): all four target UIDs (real, effective, saved, filesystem)
 * must parse, agree, and match the invoking user. A target with diverging
 * credentials (setuid-style process) is refused — the GUI's candidate
 * filtering is never the authority here. */
static int read_target_uids(const char *root, int64_t pid, uint64_t out[4])
{
    char path[MR_WS_PATH_MAX];
    char buffer[8192];
    if (snprintf(path, sizeof(path), "%s/%lld/status", root, (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    char *line = buffer;
    for (;;) {
        char *next = strchr(line, '\n');
        if (next != NULL) {
            *next = '\0';
        }
        if (strncmp(line, "Uid:", 4) == 0 && (line[4] == ' ' || line[4] == '\t')) {
            const char *cursor = line + 4;
            for (size_t i = 0; i < 4u; i++) {
                while (*cursor == ' ' || *cursor == '\t') {
                    cursor++;
                }
                if (*cursor < '0' || *cursor > '9') {
                    return -1;
                }
                unsigned long value = 0;
                while (*cursor >= '0' && *cursor <= '9') {
                    value = value * 10u + (unsigned long)(*cursor - '0');
                    if (value > 0xFFFFFFFFul) {
                        return -1;
                    }
                    cursor++;
                }
                out[i] = (uint64_t)value;
            }
            return 0;
        }
        if (next == NULL) {
            return -1;
        }
        line = next + 1;
    }
}


static int read_exe_digest(const char *root, int64_t pid, uint8_t out[32])
{
    char path[MR_WS_PATH_MAX];
    char target[MR_WS_PATH_MAX];
    if (snprintf(path, sizeof(path), "%s/%lld/exe", root, (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    ssize_t length = readlink(path, target, sizeof(target) - 1u);
    if (length <= 0) {
        return -1;
    }
    target[length] = '\0';
    sha256_bytes(target, (size_t)length, out);
    return 0;
}

/* One eligible mapping range. Eligible = readable, private (not shared), and
 * not a kernel-special named range ([stack], [vdso], [vvar], ...): the same
 * shape the cross-process planner treats as reclaimable. */
struct ws_range {
    uint64_t start;
    uint64_t end;
};

/* R8-R1 (A5): the protection audit the crossproc helper enforces, reused
 * (not re-decided) for the workingset helper: a root-owned target, a
 * protected process name or exe, or a target outside the invoking user's
 * own app scope is refused here, in the privileged helper — never only by
 * the GUI's candidate list. Returns 0 when the target is an eligible
 * user-owned application; -1 with *reason set on any protected/unknown
 * shape (fail-closed: unreadable == refused). */
static int audit_target_protection(const char *root, int64_t pid,
                                   const char **reason)
{
    char buffer[8192];

    /* Process name against the protected-name list. */
    char path[MR_WS_PATH_MAX];
    if (snprintf(path, sizeof(path), "%s/%lld/status", root, (long long)pid) < 0) {
        *reason = "target_status_unreadable";
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        *reason = "target_status_unreadable";
        return -1;
    }
    char name[256];
    int have_name = 0;
    for (char *line = buffer; line != NULL; ) {
        char *next = strchr(line, '\n');
        if (next != NULL) *next = '\0';
        if (strncmp(line, "Name:", 5) == 0) {
            const char *cursor = line + 5;
            while (*cursor == ' ' || *cursor == '\t') cursor++;
            size_t n = strlen(cursor);
            if (n >= sizeof(name)) n = sizeof(name) - 1u;
            memcpy(name, cursor, n);
            name[n] = '\0';
            have_name = 1;
            break;
        }
        line = next;
        if (line != NULL) line++;
    }
    if (!have_name) {
        *reason = "target_name_unreadable";
        return -1;
    }
    if (mr_xproc_name_is_protected(name)) {
        *reason = "target_is_protected_process";
        return -1;
    }

    /* exe path against the protected-exe list. */
    char exe[4096];
    if (snprintf(path, sizeof(path), "%s/%lld/exe", root, (long long)pid) < 0) {
        *reason = "target_exe_unverifiable";
        return -1;
    }
    ssize_t exe_len = readlink(path, exe, sizeof(exe) - 1u);
    if (exe_len < 0) {
        *reason = "target_exe_unverifiable";
        return -1;
    }
    exe[exe_len] = '\0';
    int exe_protected = mr_xproc_exe_is_protected(exe);
    if (exe_protected < 0) {
        *reason = "target_exe_unverifiable";
        return -1;
    }
    if (exe_protected != 0) {
        *reason = "target_is_protected_process";
        return -1;
    }
    return 0;
}

/* cgroup-aware variant: the user-app shape check needs the invoking uid. */
static int audit_target_cgroup_user_app(const char *root, int64_t pid,
                                        uint32_t invoking_uid, const char **reason)
{
    char path[MR_WS_PATH_MAX];
    char cgroup[8192];
    if (snprintf(path, sizeof(path), "%s/%lld/cgroup", root, (long long)pid) >= (int)sizeof(path)) {
        *reason = "target_cgroup_unverifiable";
        return -1;
    }
    if (read_text_file(path, cgroup, sizeof(cgroup)) != 0) {
        *reason = "target_cgroup_unverifiable";
        return -1;
    }
    int user_app = mr_xproc_cgroup_text_is_user_app(cgroup, invoking_uid);
    if (user_app < 0) {
        *reason = "target_cgroup_unverifiable";
        return -1;
    }
    if (user_app == 0) {
        *reason = "target_in_protected_cgroup";
        return -1;
    }
    return 0;
}

/* Parse /proc/<pid>/maps: fills the range list and returns the FNV-1a digest
 * over the eligible ranges. Returns non-zero when the file cannot be read. */
static int scan_maps(const char *root, int64_t pid, struct ws_range **out_ranges,
                     size_t *out_count, uint64_t *out_digest)
{
    char path[MR_WS_PATH_MAX];
    char buffer[MR_WS_TEXT_MAX];
    if (snprintf(path, sizeof(path), "%s/%lld/maps", root, (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }

    size_t capacity = 64;
    size_t count = 0;
    struct ws_range *ranges = malloc(capacity * sizeof(*ranges));
    if (ranges == NULL) {
        return -1;
    }

    uint64_t digest = FNV1A64_OFFSET;
    char *line = buffer;
    int failed = 0;
    for (;;) {
        char *next = strchr(line, '\n');
        if (next != NULL) {
            *next = '\0';
        }
        unsigned long start_value = 0;
        unsigned long end_value = 0;
        unsigned long inode_value = 0;
        char perms[5];
        int consumed = 0;
        /* Columns: start end perms offset dev inode [pathname]. %n lands the
         * cursor right after the inode, so the pathname (when present) is the
         * remainder and [stack]/[vdso]/... are recognisable by their '['. */
        int fields = sscanf(line, "%lx-%lx %4s %*x %*s %lu%n",
                            &start_value, &end_value, perms, &inode_value, &consumed);
        /* The two suppressed conversions (%*x, %*s) do not count toward the
         * return value, so a well-formed line yields exactly 4. */
        if (fields == 4 && end_value > start_value) {
            uint64_t start = (uint64_t)start_value;
            uint64_t end = (uint64_t)end_value;
            const char *name = line + consumed;
            while (*name == ' ' || *name == '\t') {
                name++;
            }
            int special = (name[0] == '[');
            int shared = (perms[3] == 's');
            int readable = (perms[0] == 'r');
            if (readable && !shared && !special) {
                if (count == capacity) {
                    size_t bigger = capacity * 2u;
                    struct ws_range *grown = realloc(ranges, bigger * sizeof(*ranges));
                    if (grown == NULL) {
                        failed = 1;
                        break;
                    }
                    ranges = grown;
                    capacity = bigger;
                }
                ranges[count].start = start;
                ranges[count].end = end;
                count++;
                digest = fnv1a64_u64(digest, start);
                digest = fnv1a64_u64(digest, end);
            }
        }
        if (next == NULL) {
            break;
        }
        line = next + 1;
    }

    if (failed) {
        free(ranges);
        return -1;
    }
    *out_ranges = ranges;
    *out_count = count;
    *out_digest = digest;
    return 0;
}

/* ---------------------------------------------------------------------------
 * Pressure readers. All read-only, all from the helper's own roots.
 * ------------------------------------------------------------------------- */
static int64_t read_mem_available_kib(void)
{
    char path[MR_WS_PATH_MAX];
    char buffer[8192];
    if (snprintf(path, sizeof(path), "%s/meminfo", proc_root()) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    char *line = buffer;
    for (;;) {
        char *next = strchr(line, '\n');
        if (next != NULL) {
            *next = '\0';
        }
        if (strncmp(line, "MemAvailable:", 13) == 0) {
            char *end = NULL;
            unsigned long long value = strtoull(line + 13, &end, 10);
            if (end == line + 13) {
                return -1;
            }
            if (value > (unsigned long long)INT64_MAX / 2ull) {
                return -1;
            }
            return (int64_t)value;
        }
        if (next == NULL) {
            return -1;
        }
        line = next + 1;
    }
}

/* PSI "some" avg300 in centi-percentage ("7.88" -> 788). */
static uint64_t read_psi_some_avg300_centi(void)
{
    char path[MR_WS_PATH_MAX];
    char buffer[4096];
    if (snprintf(path, sizeof(path), "%s/pressure/memory", proc_root()) >= (int)sizeof(path)) {
        return UINT64_MAX;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return UINT64_MAX;
    }
    char *some = strstr(buffer, "some ");
    if (some == NULL) {
        return UINT64_MAX;
    }
    char *avg = strstr(some, "avg300=");
    if (avg == NULL) {
        return UINT64_MAX;
    }
    avg += 7;
    char *end = NULL;
    double value = strtod(avg, &end);
    if (end == avg || value < 0.0) {
        return UINT64_MAX;
    }
    double centi = value * 100.0 + 0.5;
    if (centi >= 1.0e12) {
        return UINT64_MAX;
    }
    return (uint64_t)centi;
}

static uint64_t read_vmstat_pswpin(void)
{
    char path[MR_WS_PATH_MAX];
    char buffer[16384];
    if (snprintf(path, sizeof(path), "%s/vmstat", proc_root()) >= (int)sizeof(path)) {
        return UINT64_MAX;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return UINT64_MAX;
    }
    char *line = buffer;
    for (;;) {
        char *next = strchr(line, '\n');
        if (next != NULL) {
            *next = '\0';
        }
        if (strncmp(line, "pswpin ", 7) == 0) {
            char *end = NULL;
            unsigned long long value = strtoull(line + 7, &end, 10);
            if (end == line + 7) {
                return UINT64_MAX;
            }
            return (uint64_t)value;
        }
        if (next == NULL) {
            return UINT64_MAX;
        }
        line = next + 1;
    }
}

/* What the swap layout looks like right now. */
enum ws_swap_state {
    WS_SWAP_UNKNOWN = 0,   /* /proc/swaps UNREADABLE — telemetry unavailable */
    WS_SWAP_OK = 1,        /* readable, at least one swap device */
    /* R8-R1 (A3): readable and NO swap devices at all — only this state may
     * skip the swap-pressure gates, and only because "no swap" was VERIFIED. */
    WS_SWAP_NONE = 2
};

struct ws_swap_info {
    int zram_present;      /* at least one zram swap device */
    int disk_swap_present; /* at least one non-zram swap device */
    int zram_stat_ok;      /* R8-R1 (A3): the zram device's mm_stat/disksize
                            * were both readable — the near-full gate's
                            * evidence. 0 with zram_present=1 means UNKNOWN
                            * occupancy, which refuses the run. */
    uint64_t zram_data;    /* orig bytes on the near-full-relevant zram device */
    uint64_t zram_disksize;
};

static int basename_is_zram(const char *path)
{
    const char *name = strrchr(path, '/');
    name = (name == NULL) ? path : name + 1;
    if (strncmp(name, "zram", 4) != 0) {
        return 0;
    }
    const char *digits = name + 4;
    if (*digits == '\0') {
        return 0;
    }
    for (const char *p = digits; *p != '\0'; p++) {
        if (*p < '0' || *p > '9') {
            return 0;
        }
    }
    return 1;
}

static int read_mm_stat_ratio(const char *zram_name, struct ws_swap_info *info)
{
    char path[MR_WS_PATH_MAX];
    char buffer[1024];
    if (snprintf(path, sizeof(path), "%s/block/%s/mm_stat", sys_root(), zram_name) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    /* mm_stat columns (kernel Documentation/admin-guide/blockdev/zram.rst):
     * orig_data_size compr_data_size mem_used_total ... The near-full gate is
     * data / disksize, where DATA is the first column (original, uncompressed
     * bytes stored) and DISKSIZE is the device capacity, published as its own
     * sysfs file (disksize is NOT an mm_stat column). */
    char *end1 = NULL;
    unsigned long long orig = strtoull(buffer, &end1, 10);
    if (end1 == buffer) {
        return -1;
    }
    char disk_path[MR_WS_PATH_MAX];
    char disk_buffer[64];
    if (snprintf(disk_path, sizeof(disk_path), "%s/block/%s/disksize", sys_root(), zram_name) >= (int)sizeof(disk_path)) {
        return -1;
    }
    if (read_text_file(disk_path, disk_buffer, sizeof(disk_buffer)) != 0) {
        return -1;
    }
    char *end2 = NULL;
    unsigned long long disksize = strtoull(disk_buffer, &end2, 10);
    if (end2 == disk_buffer || disksize == 0) {
        return -1;
    }
    info->zram_disksize = (uint64_t)disksize;
    info->zram_data = (uint64_t)orig;
    return 0;
}

static int read_swap_info(struct ws_swap_info *info)
{
    char path[MR_WS_PATH_MAX];
    char buffer[8192];
    memset(info, 0, sizeof(*info));
    if (snprintf(path, sizeof(path), "%s/swaps", proc_root()) >= (int)sizeof(path)) {
        return -1;
    }
    if (read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    char *line = buffer;
    int header = 1;
    int saw_any = 0;
    for (;;) {
        char *next = strchr(line, '\n');
        if (next != NULL) {
            *next = '\0';
        }
        if (!header) {
            char *cursor = line;
            while (*cursor == ' ' || *cursor == '\t') {
                cursor++;
            }
            if (*cursor != '\0') {
                char *name_end = cursor;
                while (*name_end != '\0' && *name_end != ' ' && *name_end != '\t') {
                    name_end++;
                }
                char saved = *name_end;
                *name_end = '\0';
                char type_buf[32];
                type_buf[0] = '\0';
                if (saved != '\0') {
                    char *type_cursor = name_end + 1;
                    while (*type_cursor == ' ' || *type_cursor == '\t') {
                        type_cursor++;
                    }
                    size_t tl = 0;
                    while (type_cursor[tl] != '\0' && type_cursor[tl] != ' ' &&
                           type_cursor[tl] != '\t' && tl + 1u < sizeof(type_buf)) {
                        type_buf[tl] = type_cursor[tl];
                        tl++;
                    }
                    type_buf[tl] = '\0';
                }
                /* R8-R1 (A3): strict parse. A non-empty data line whose swap
                 * type is unrecognisable means the table is CORRUPT, not
                 * empty — corrupt evidence refuses the run, it never slips
                 * through as "verified no swap". */
                if (type_buf[0] != '\0' &&
                    strcmp(type_buf, "partition") != 0 &&
                    strcmp(type_buf, "file") != 0) {
                    return -1;
                }
                if (strcmp(type_buf, "partition") == 0 || strcmp(type_buf, "file") == 0) {
                    saw_any = 1;
                    if (basename_is_zram(cursor)) {
                        info->zram_present = 1;
                        /* The near-full check uses the FIRST zram device's
                         * mm_stat; multiple zram devices all drain together.
                         * cursor is the full /proc/swaps device path, but the
                         * sysfs layout is keyed on the basename. */
                        const char *slash = strrchr(cursor, '/');
                        const char *zname = (slash == NULL) ? cursor : slash + 1;
                        if (info->zram_disksize == 0) {
                            if (read_mm_stat_ratio(zname, info) == 0) {
                                info->zram_stat_ok = 1;
                            }
                        } else {
                            info->zram_stat_ok = 1;
                        }
                    } else {
                        info->disk_swap_present = 1;
                    }
                }
            }
        }
        header = 0;
        if (next == NULL) {
            break;
        }
        line = next + 1;
    }
    return saw_any ? WS_SWAP_OK : WS_SWAP_NONE;
}

/* Evaluate gates 1..3. Returns a pressure reason, or MR_WS_PRESSURE_NONE.
 * pswpin_baseline: the run's own first reading of /proc/vmstat; gate 2 needs
 * growth measured by the helper itself, never a caller-supplied number. */
static uint8_t evaluate_pressure_gates(uint64_t pswpin_baseline)
{
    /* R8-R1 (A3): every gate below runs on evidence; when the evidence for a
     * gate is UNREADABLE the run is refused — an unreadable source is never
     * treated as "no swap activity" / "no pressure". */
    struct ws_swap_info swap;
    int swap_state = read_swap_info(&swap);
    if (swap_state < 0) {
        /* /proc/swaps missing, unreadable or corrupt: the swap picture is
         * UNKNOWN, and both swap gates depend on it. */
        return (uint8_t)MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE;
    }
    if (swap_state == WS_SWAP_OK) {
        /* Gate 1: any zram swap device with data/disksize >= 90%. With a zram
         * device present but its mm_stat/disksize unreadable, occupancy is
         * UNKNOWN — refused, never skipped. */
        if (swap.zram_present && !swap.zram_stat_ok) {
            return (uint8_t)MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE;
        }
        if (swap.zram_present && swap.zram_disksize > 0 &&
            swap.zram_data * MR_WS_ZRAM_FULL_DEN >= swap.zram_disksize * MR_WS_ZRAM_FULL_NUM) {
            return (uint8_t)MR_WS_PRESSURE_ZRAM_NEAR_FULL;
        }
        /* Gate 2: measured swap-in growth on a non-zram device. Both the
         * baseline and the current reading must be verifiable. */
        if (swap.disk_swap_present) {
            uint64_t current = read_vmstat_pswpin();
            if (pswpin_baseline == UINT64_MAX || current == UINT64_MAX) {
                return (uint8_t)MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE;
            }
            if (current > pswpin_baseline) {
                return (uint8_t)MR_WS_PRESSURE_DISK_SWAP_ACTIVE;
            }
        }
    }
    /* Gate 3: PSI some avg300 above the stop threshold. An unreadable PSI is
     * ALSO a refusal: pressure evidence is mandatory, not optional. */
    uint64_t psi = read_psi_some_avg300_centi();
    if (psi == UINT64_MAX) {
        return (uint8_t)MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE;
    }
    if (psi > MR_WS_PSI_STOP_CENTI) {
        return (uint8_t)MR_WS_PRESSURE_PSI_HIGH;
    }
    return (uint8_t)MR_WS_PRESSURE_NONE;
}

/* ---------------------------------------------------------------------------
 * Request validation (structure only; identity re-verification is separate).
 * ------------------------------------------------------------------------- */
static int app_scope_shape_ok(const char *scope)
{
    /* ^app-[A-Za-z0-9._-]+$ and it must fit the fixed field with its NUL. */
    size_t length = 0;
    while (scope[length] != '\0') {
        length++;
    }
    if (length < 5u || length > 63u) {
        return 0;
    }
    if (strncmp(scope, "app-", 4) != 0) {
        return 0;
    }
    for (size_t i = 4; i < length; i++) {
        char c = scope[i];
        int ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                 (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-';
        if (!ok) {
            return 0;
        }
    }
    return 1;
}

static int validate_request(const struct mr_workingset_request *req,
                            struct mr_workingset_reply *reply)
{
    reply->requested_bytes = req->max_bytes;
    if (req->protocol != MR_WORKINGSET_PROTOCOL_VERSION) {
        reply->status = (uint32_t)MR_WS_BAD_REQUEST;
        return MR_WS_BAD_REQUEST;
    }
    if (req->action != (uint32_t)MR_WS_ACTION_PROCESS &&
        req->action != (uint32_t)MR_WS_ACTION_SCOPE) {
        reply->status = (uint32_t)MR_WS_BAD_REQUEST;
        return MR_WS_BAD_REQUEST;
    }
    /* Budget: above the hard ceiling is REFUSED, never silently reduced. */
    if (req->max_bytes > MR_WORKINGSET_MAX_BYTES_HARD) {
        reply->status = (uint32_t)MR_WS_BUDGET_REFUSED;
        return MR_WS_BUDGET_REFUSED;
    }
    if (req->max_batches == 0u) {
        reply->status = (uint32_t)MR_WS_BAD_REQUEST;
        return MR_WS_BAD_REQUEST;
    }
    /* R8-R1 (A4): the reserve is mandatory and enforced HERE, in the
     * privileged helper, from its own MemAvailable reads. A caller passing 0
     * (or anything below the approved floor) must not be able to waive the
     * system's own headroom, so the request is refused outright. */
    if (req->action == (uint32_t)MR_WS_ACTION_PROCESS) {
        if (req->reserve_bytes < MR_WORKINGSET_RESERVE_BYTES_MIN) {
            reply->status = (uint32_t)MR_WS_BAD_REQUEST;
            return MR_WS_BAD_REQUEST;
        }
    }
    if (req->action == (uint32_t)MR_WS_ACTION_PROCESS) {
        if (req->pid <= 0) {
            reply->status = (uint32_t)MR_WS_BAD_REQUEST;
            return MR_WS_BAD_REQUEST;
        }
        /* Without the digest the identity check could not run at all; the
         * contract says refuse rather than skip. */
        if (req->exe_digest_valid != 1u) {
            reply->status = (uint32_t)MR_WS_BAD_REQUEST;
            return MR_WS_BAD_REQUEST;
        }
        if (req->scope_hash == 0u && req->region_digest == 0u) {
            reply->status = (uint32_t)MR_WS_BAD_REQUEST;
            return MR_WS_BAD_REQUEST;
        }
        return MR_WS_OK;
    }
    /* SCOPE: name shape only. The helper derives the cgroup path itself, so a
     * path-like name (or any name outside the alphabet) is invalid. */
    if (!app_scope_shape_ok(req->app_scope)) {
        reply->status = (uint32_t)MR_WS_BAD_REQUEST;
        return MR_WS_BAD_REQUEST;
    }
    return MR_WS_OK;
}

/* ---------------------------------------------------------------------------
 * TOCTOU five-step review. Everything here re-derives identity from the
 * helper's own roots; nothing is trusted from the request.
 * ------------------------------------------------------------------------- */
struct ws_target_ctx {
    int pidfd;
    struct ws_range *ranges;
    size_t range_count;
    uint64_t maps_digest;  /* R8-R1 (A1): the digest this review verified —
                            * every batch re-checks the live digest against it. */
};

static int toctou_verify(const struct mr_workingset_request *req,
                         uint32_t invoking_uid,
                         struct mr_workingset_reply *reply,
                         struct ws_target_ctx *ctx)
{
    memset(ctx, 0, sizeof(*ctx));
    ctx->pidfd = -1;

    const char *root = proc_root();

    /* Step 1: the pidfd binds to this exact process instance. */
    int pidfd = open_pidfd(req->pid);
    if (pidfd < 0) {
        reply->error_code = (int64_t)errno;
        reply->status = (uint32_t)MR_WS_TARGET_GONE;
        return MR_WS_TARGET_GONE;
    }
    ctx->pidfd = pidfd;

    /* Step 2: start_time must match, so a recycled pid is refused. The pidfd
     * + start_time pair also closes the execve race: a same-pid replacement
     * process cannot reproduce the pinned start_time. */
    int64_t start_time = 0;
    if (read_start_time(root, req->pid, &start_time) != 0 || start_time != req->start_time) {
        reply->error_code = (int64_t)ESRCH;
        reply->status = (uint32_t)MR_WS_TARGET_GONE;
        return MR_WS_TARGET_GONE;
    }

    /* Step 3 (R8-R1 A5): all four target UIDs — real, effective, saved,
     * filesystem — must parse, agree, equal the invoking user, and the
     * target must not be root-owned. */
    uint64_t uids[4] = {0, 0, 0, 0};
    if (read_target_uids(root, req->pid, uids) != 0 ||
        uids[0] != uids[1] || uids[0] != uids[2] || uids[0] != uids[3]) {
        reply->error_code = (int64_t)EACCES;
        reply->status = (uint32_t)MR_WS_WRONG_OWNER;
        return MR_WS_WRONG_OWNER;
    }
    if (uids[0] == 0u) {
        reply->error_code = (int64_t)EACCES;
        reply->status = (uint32_t)MR_WS_WRONG_OWNER;
        return MR_WS_WRONG_OWNER;
    }
    if (uids[0] != (uint64_t)invoking_uid) {
        reply->error_code = (int64_t)EACCES;
        reply->status = (uint32_t)MR_WS_WRONG_OWNER;
        return MR_WS_WRONG_OWNER;
    }

    /* Step 3b (R8-R1 A5): the same protection audit the crossproc helper
     * enforces — protected names/exes and the invoking user's own app-scope
     * cgroup shape — re-derived here, in the privileged helper. */
    const char *audit_reason = NULL;
    if (audit_target_protection(root, req->pid, &audit_reason) != 0 ||
        audit_target_cgroup_user_app(root, req->pid, invoking_uid, &audit_reason) != 0) {
        (void)audit_reason;
        reply->error_code = (int64_t)EACCES;
        reply->status = (uint32_t)MR_WS_WRONG_OWNER;
        return MR_WS_WRONG_OWNER;
    }

    /* Step 4: the resolved exe path digest must match what the user reviewed. */
    uint8_t digest[32];
    if (read_exe_digest(root, req->pid, digest) != 0 ||
        memcmp(digest, req->exe_digest, sizeof(digest)) != 0) {
        reply->error_code = (int64_t)EIDRM;
        reply->status = (uint32_t)MR_WS_IDENTITY_CHANGED;
        return MR_WS_IDENTITY_CHANGED;
    }

    /* Step 5: re-compute the mapping digest over the eligible ranges; the
     * ranges are kept for the batch loop, so the reclaim set is exactly the
     * one this review saw. The digest is retained so every batch can verify
     * the target's maps have not moved underneath it. */
    uint64_t maps_digest = 0;
    if (scan_maps(root, req->pid, &ctx->ranges, &ctx->range_count, &maps_digest) != 0) {
        reply->error_code = (int64_t)EACCES;
        reply->status = (uint32_t)MR_WS_IDENTITY_CHANGED;
        return MR_WS_IDENTITY_CHANGED;
    }
    ctx->maps_digest = maps_digest;
    int matches = (req->scope_hash == 0u || req->scope_hash == maps_digest) &&
                  (req->region_digest == 0u || req->region_digest == maps_digest);
    if (!matches) {
        free(ctx->ranges);
        ctx->ranges = NULL;
        ctx->range_count = 0;
        reply->error_code = (int64_t)EIDRM;
        reply->status = (uint32_t)MR_WS_IDENTITY_CHANGED;
        return MR_WS_IDENTITY_CHANGED;
    }
    return MR_WS_OK;
}

static void finish_reply_pressure(struct mr_workingset_reply *reply, uint8_t reason)
{
    reply->stopped_by_pressure = 1u;
    reply->pressure_reason = reason;
}

/* ---------------------------------------------------------------------------
 * Public entry points.
 * ------------------------------------------------------------------------- */
int mr_workingset_validate(const struct mr_workingset_request *req,
                           uint32_t invoking_uid,
                           struct mr_workingset_reply *reply)
{
    if (req == NULL || reply == NULL) {
        return MR_WS_BAD_REQUEST;
    }
    memset(reply, 0, sizeof(*reply));
    reply->protocol = MR_WORKINGSET_PROTOCOL_VERSION;

    int status = validate_request(req, reply);
    if (status != MR_WS_OK) {
        return status;
    }
    if (req->action == (uint32_t)MR_WS_ACTION_SCOPE) {
        /* Structurally valid; the scope itself is not consulted here because
         * validation must cause zero reads of kernel scope state. */
        reply->status = (uint32_t)MR_WS_OK;
        return MR_WS_OK;
    }
    struct ws_target_ctx ctx;
    status = toctou_verify(req, invoking_uid, reply, &ctx);
    if (status != MR_WS_OK) {
        if (ctx.pidfd >= 0) {
            (void)close(ctx.pidfd);
        }
        free(ctx.ranges);
        return status;
    }
    (void)close(ctx.pidfd);
    free(ctx.ranges);
    reply->status = (uint32_t)MR_WS_OK;
    return MR_WS_OK;
}

int mr_workingset_run(const struct mr_workingset_request *req,
                      uint32_t invoking_uid,
                      struct mr_workingset_reply *reply)
{
    if (req == NULL || reply == NULL) {
        return MR_WS_BAD_REQUEST;
    }
    memset(reply, 0, sizeof(*reply));
    reply->protocol = MR_WORKINGSET_PROTOCOL_VERSION;
    reply->requested_bytes = req->max_bytes;

    int status = validate_request(req, reply);
    if (status != MR_WS_OK) {
        return status;
    }

    if (req->action == (uint32_t)MR_WS_ACTION_SCOPE) {
        /* Zero-side-effect refusal: the cgroup memory.reclaim write channel is
         * not implemented in this tree (design §9 — each install item needs
         * its own approval), and the zero-write discipline forbids the
         * write-capable open it would need. Report exactly that. */
        reply->status = (uint32_t)MR_WS_NOT_DELEGATED;
        return MR_WS_NOT_DELEGATED;
    }

    /* Pressure precheck (gates 1-3) BEFORE any identity work: on an already
     * saturating machine the helper should not even open the target. An
     * UNREADABLE telemetry source refuses the run — it is not "no pressure". */
    reply->psi_some_avg300_before_centi = read_psi_some_avg300_centi();
    reply->psi_before_valid = (reply->psi_some_avg300_before_centi != UINT64_MAX) ? 1u : 0u;
    uint64_t pswpin_baseline = read_vmstat_pswpin();
    uint8_t reason = evaluate_pressure_gates(pswpin_baseline);
    if (reason != (uint8_t)MR_WS_PRESSURE_NONE) {
        finish_reply_pressure(reply, reason);
        reply->status = (uint32_t)MR_WS_PRESSURE_REFUSED;
        return MR_WS_PRESSURE_REFUSED;
    }

    /* TOCTOU five-step review, completed before the first madvise. */
    struct ws_target_ctx ctx;
    status = toctou_verify(req, invoking_uid, reply, &ctx);
    if (status != MR_WS_OK) {
        if (ctx.pidfd >= 0) {
            (void)close(ctx.pidfd);
        }
        free(ctx.ranges);
        return status;
    }

    /* R8-R1 (A2): MemAvailable is MANDATORY evidence before the first
     * write. Unreadable, missing or malformed meminfo refuses the whole run
     * with zero writes — it is never reinterpreted as "0 KiB free" or
     * "infinite headroom". */
    int64_t mem_before = read_mem_available_kib();
    if (mem_before < 0) {
        reply->mem_available_before_valid = 0u;
        reply->mem_available_before_kib = 0u;
        reply->status = (uint32_t)MR_WS_MEASUREMENT_UNAVAILABLE;
        reply->error_code = (int64_t)EIO;
        return (int)reply->status;
    }
    reply->mem_available_before_valid = 1u;
    reply->mem_available_before_kib = (uint64_t)mem_before;

    uint64_t remaining = req->max_bytes;
    uint32_t batch_limit = req->max_batches;
    if (batch_limit > MR_WORKINGSET_MAX_BATCHES) {
        batch_limit = MR_WORKINGSET_MAX_BATCHES;
    }
    uint64_t batch_bytes_cap = MR_WORKINGSET_BATCH_BYTES;

    reply->status = (uint32_t)MR_WS_OK;

    for (size_t r = 0; r < ctx.range_count && remaining > 0u; r++) {
        uint64_t start = ctx.ranges[r].start;
        uint64_t end = ctx.ranges[r].end;
        while (end > start && remaining > 0u) {
            if (reply->batches_attempted >= batch_limit) {
                /* Bounded loop: the batch cap is a ceiling the caller cannot
                 * raise. Budget was left unspent, so this run is partial, and
                 * that is reported as such -- never as a clean OK. */
                if (remaining > 0u) {
                    reply->status = (uint32_t)MR_WS_PARTIAL;
                }
                goto done;
            }
            uint64_t take = end - start;
            if (take > batch_bytes_cap) {
                take = batch_bytes_cap;
            }
            if (take > remaining) {
                take = remaining;
            }

            /* Inter-batch boundary (R8-R1 A1): after the first batch, the
             * FULL identity review runs again before touching the target:
             * pidfd instance + start_time, all four UIDs, exe digest, live
             * maps digest, and every pressure gate. A pidfd cannot by itself
             * detect execve of a same-pid successor — start_time does — and
             * a re-map inside the SAME instance invalidates the saved
             * ranges, so the live digest must match the reviewed one; stale
             * ranges are never used after any identity failure. */
            if (reply->batches_attempted > 0u) {
                int64_t start_time = 0;
                uint64_t uids[4] = {0, 0, 0, 0};
                uint8_t digest[32];
                struct ws_range *live_ranges = NULL;
                size_t live_count = 0;
                uint64_t live_digest = 0;
                const char *audit_reason = NULL;
                if (read_start_time(proc_root(), req->pid, &start_time) != 0 ||
                    start_time != req->start_time) {
                    reply->status = (uint32_t)MR_WS_TARGET_GONE;
                    goto done;
                }
                if (read_target_uids(proc_root(), req->pid, uids) != 0 ||
                    uids[0] != uids[1] || uids[0] != uids[2] || uids[0] != uids[3] ||
                    uids[0] == 0u || uids[0] != (uint64_t)invoking_uid) {
                    reply->status = (uint32_t)MR_WS_WRONG_OWNER;
                    goto done;
                }
                if (read_exe_digest(proc_root(), req->pid, digest) != 0 ||
                    memcmp(digest, req->exe_digest, sizeof(digest)) != 0) {
                    reply->status = (uint32_t)MR_WS_IDENTITY_CHANGED;
                    goto done;
                }
                if (scan_maps(proc_root(), req->pid, &live_ranges, &live_count, &live_digest) != 0 ||
                    live_digest != ctx.maps_digest) {
                    free(live_ranges);
                    reply->status = (uint32_t)MR_WS_IDENTITY_CHANGED;
                    goto done;
                }
                free(live_ranges);
                if (audit_target_protection(proc_root(), req->pid, &audit_reason) != 0 ||
                    audit_target_cgroup_user_app(proc_root(), req->pid, invoking_uid, &audit_reason) != 0) {
                    reply->status = (uint32_t)MR_WS_WRONG_OWNER;
                    goto done;
                }
                reason = evaluate_pressure_gates(pswpin_baseline);
                if (reason != (uint8_t)MR_WS_PRESSURE_NONE) {
                    finish_reply_pressure(reply, reason);
                    reply->status = (uint32_t)MR_WS_PARTIAL;
                    goto done;
                }
            }

            /* Gate 4 (R8-R1 A2): MemAvailable is mandatory before EVERY
             * batch and must stay above the reserve, measured by the helper
             * itself, with THIS batch's size taken into account. An
             * unreadable reading refuses further batches — never treated as
             * "infinite headroom" or "0 KiB free". */
            int64_t avail = read_mem_available_kib();
            if (avail < 0) {
                reply->mem_available_before_valid = 0u;
                reply->mem_available_before_kib = 0u;
                reply->status = (reply->batches_attempted == 0u)
                                    ? (uint32_t)MR_WS_MEASUREMENT_UNAVAILABLE
                                    : (uint32_t)MR_WS_PARTIAL;
                reply->error_code = (int64_t)EIO;
                finish_reply_pressure(reply, (uint8_t)MR_WS_PRESSURE_TELEMETRY_UNAVAILABLE);
                goto done;
            }
            reply->mem_available_before_valid = 1u;
            reply->mem_available_before_kib = (uint64_t)avail;
            {
                uint64_t avail_bytes = (uint64_t)avail * 1024u;
                if (avail_bytes < req->reserve_bytes + take) {
                    finish_reply_pressure(reply, (uint8_t)MR_WS_PRESSURE_MEMAVAIL_FLOOR);
                    if (reply->batches_attempted == 0u) {
                        reply->status = (uint32_t)MR_WS_PRESSURE_REFUSED;
                    } else {
                        reply->status = (uint32_t)MR_WS_PARTIAL;
                    }
                    goto done;
                }
            }

            struct iovec batch;
            batch.iov_base = (void *)(uintptr_t)start;
            batch.iov_len = (size_t)take;
            reply->batches_attempted++;
            errno = 0;
            long covered = call_process_madvise(ctx.pidfd, &batch, 1u, MADV_PAGEOUT, 0u);
            if (covered < 0) {
                /* Negative return: the syscall itself failed for this batch.
                 * Nothing was advised (advised_bytes is only accumulated for
                 * a call that reached the kernel's accounting) — stop, and
                 * report the errno. Never retried. */
                reply->error_code = (int64_t)errno;
                reply->batches_rejected++;
                reply->status = (uint32_t)MR_WS_IO_ERROR;
                goto done;
            }
            if ((uint64_t)covered > (uint64_t)take) {
                /* The kernel may never claim to have processed more than the
                 * single iovec submitted. Treat that as a protocol
                 * violation, not as success. */
                reply->error_code = (int64_t)EPROTO;
                reply->batches_rejected++;
                reply->status = (uint32_t)MR_WS_IO_ERROR;
                goto done;
            }
            /* requested/advised/accepted stay separate: requested is the
             * budget asked for (set at entry), advised is what THIS helper
             * submitted to the kernel, accepted is what the kernel reports
             * it actually processed for those submissions. */
            reply->advised_bytes += take;
            reply->accepted_bytes += (uint64_t)covered;
            if ((uint64_t)covered == (uint64_t)take) {
                reply->batches_accepted++;
            } else {
                /* R8-R3 (A): short (0 < covered < take) or zero return. The
                 * un-processed remainder (take - covered) is NOT retried and
                 * NOT silently skipped: the run stops here with an explicit
                 * status so no run can end OK while regions were skipped.
                 * shortfall stays visible as advised - accepted. */
                reply->batches_rejected++;
                reply->status = (uint32_t)MR_WS_SHORT_RETURN;
                goto done;
            }

            start += take;
            remaining -= take;
        }
    }

done:
    ;
    int64_t mem_after = read_mem_available_kib();
    reply->mem_available_after_valid = (mem_after >= 0) ? 1u : 0u;
    reply->mem_available_after_kib = mem_after < 0 ? 0u : (uint64_t)mem_after;
    reply->psi_some_avg300_after_centi = read_psi_some_avg300_centi();
    reply->psi_after_valid =
        (reply->psi_some_avg300_after_centi != UINT64_MAX) ? 1u : 0u;
    if (ctx.pidfd >= 0) {
        (void)close(ctx.pidfd);
    }
    free(ctx.ranges);
    return (int)reply->status;
}

int mr_workingset_mglru_probe(struct mr_workingset_mglru_age *out)
{
    if (out == NULL) {
        return MR_WS_MGLRU_UNSUPPORTED;
    }
    memset(out, 0, sizeof(*out));
    char path[MR_WS_PATH_MAX];
    if (snprintf(path, sizeof(path), "%s/kernel/mm/lru_gen", sys_root()) >= (int)sizeof(path)) {
        return MR_WS_MGLRU_UNSUPPORTED;
    }
    struct stat info;
    if (stat(path, &info) != 0 || !S_ISDIR(info.st_mode)) {
        /* Absent (pre-5.19 kernels or MGLR disabled): report that, and do
         * NOT fall back to any other speculative source. */
        return MR_WS_MGLRU_UNSUPPORTED;
    }
    /* Present — the sysfs directory exposes only `enabled` and `min_ttl_ms`.
     * The per-generation age readout lives in the kernel's debug filesystem,
     * which is root-only and a testing interface this implementation must
     * never touch (design §7). With no read-only generations channel the
     * estimate stays unusable. */
    return MR_WS_MGLRU_UNREADABLE;
}

#ifdef MEMREDUCT_TESTING
/* Digest of a pid's eligible mapping ranges, computed by the very same scan
 * the run uses, so tests can fill a matching request (and a real self-targeted
 * run can be prepared without duplicating the digest algorithm in Python). */
uint64_t mr_workingset_test_mapping_digest(int64_t pid)
{
    struct ws_range *ranges = NULL;
    size_t count = 0;
    uint64_t digest = 0;
    if (scan_maps(proc_root(), pid, &ranges, &count, &digest) != 0) {
        return 0;
    }
    free(ranges);
    return digest;
}
#endif /* MEMREDUCT_TESTING */
