/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * workingset_bridge — unprivileged GUI bridge to the Q18-C workingset helper.
 *
 * Shape mirrors async_crossproc.c on purpose: at most one run in flight, no
 * retry after any terminal answer, pkexec with a literal argv (the fixed
 * helper path plus the one fixed verb), and a helper binary that is opened
 * component-by-component with O_NOFOLLOW and scanned for the exact protocol
 * marker before it is ever launched. The protocol itself is different — the
 * request is a fixed-size struct on stdin and the reply a fixed-size struct
 * on stdout — so parsing here is structural, never textual.
 *
 * The identity digests sent to the helper are recomputed by this translation
 * unit from /proc (SHA-256 of the resolved exe path, FNV-1a over the eligible
 * mapping ranges), independent of both crossproc_candidates.c (which uses the
 * xproc digest primitives) and the helper's own re-derivation. If any two of
 * the three disagree, the helper refuses with IDENTITY_CHANGED: fail-closed is
 * the designed behaviour, not a defect.
 */
#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <spawn.h>
#include <stdint.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "workingset_bridge.h"
#include "workingset_helper.h"

_Static_assert(MR_WSBR_PROTOCOL_VERSION == MR_WORKINGSET_PROTOCOL_VERSION,
               "the bridge and the helper must agree on one protocol version");

extern char **environ;

#define MR_WSBR_PKEXEC_PATH_OVERRIDE "MEMREDUCT_TEST_WSBR_PKEXEC"
#define MR_WSBR_HELPER_PATH_OVERRIDE "MEMREDUCT_TEST_WSBR_HELPER"
#define MR_WSBR_POLICY_PATH_OVERRIDE "MEMREDUCT_TEST_WSBR_POLICY"

/* The reply is a fixed-size struct. Anything larger on stdout is foreign
 * output and cannot be an answer; anything smaller is an unreadable answer. */
#define MR_WSBR_REPLY_BYTES_MAX 1024u

/* Fixed ceilings, mirrored from the helper's own constants. The helper clamps
 * or refuses again; these keep an oversized request from ever being built. */
#define MR_WSBR_MAX_BYTES_HARD ((int64_t)MR_WORKINGSET_MAX_BYTES_HARD)
#define MR_WSBR_MAX_BATCHES ((int64_t)MR_WORKINGSET_MAX_BATCHES)

/* ---------------------------------------------------------------------------
 * Capability switch. Two translation units define mr_workingset_gui_enabled();
 * the default one answers 0, and the production build script swaps in the
 * enabled one. Same pattern as the page-cache, crossproc and advise gates.
 * ------------------------------------------------------------------------- */
extern int64_t mr_workingset_gui_enabled(void);

/* ---------------------------------------------------------------------------
 * FNV-1a 64 over the eligible mapping ranges — byte-for-byte the helper's own
 * primitive (byte-wise little-endian per u64), so an accidental drift in
 * either implementation is caught by tests, not by a failed reclaim.
 * ------------------------------------------------------------------------- */
#define WSBR_FNV_OFFSET 14695981039346656037ULL
#define WSBR_FNV_PRIME 1099511628211ULL

static uint64_t wsbr_fnv1a64_u64(uint64_t hash, uint64_t value)
{
    for (size_t i = 0; i < 8u; i++) {
        hash ^= (uint8_t)(value >> (i * 8u));
        hash *= WSBR_FNV_PRIME;
    }
    return hash;
}

/* ---------------------------------------------------------------------------
 * SHA-256 of the resolved exe path — mirrors the helper's implementation.
 * ------------------------------------------------------------------------- */
static const uint32_t wsbr_sha256_k[64] = {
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

static uint32_t wsbr_sha256_rotr(uint32_t value, unsigned bits)
{
    return (value >> bits) | (value << (32u - bits));
}

struct wsbr_sha256_ctx {
    uint32_t state[8];
    uint64_t bit_count;
    uint8_t buffer[64];
    size_t buffer_used;
};

static void wsbr_sha256_init(struct wsbr_sha256_ctx *ctx)
{
    ctx->state[0] = 0x6a09e667u;
    ctx->state[1] = 0xbb67ae85u;
    ctx->state[2] = 0x3c6ef372u;
    ctx->state[3] = 0xa54ff53au;
    ctx->state[4] = 0x510e527fu;
    ctx->state[5] = 0x9b05688cu;
    ctx->state[6] = 0x1f83d9abu;
    ctx->state[7] = 0x5be0cd19u;
    ctx->bit_count = 0;
    ctx->buffer_used = 0;
}

static void wsbr_sha256_compress(struct wsbr_sha256_ctx *ctx, const uint8_t *block)
{
    uint32_t w[64];
    for (size_t i = 0; i < 16u; i++) {
        w[i] = ((uint32_t)block[i * 4u] << 24) |
               ((uint32_t)block[i * 4u + 1u] << 16) |
               ((uint32_t)block[i * 4u + 2u] << 8) |
               (uint32_t)block[i * 4u + 3u];
    }
    for (size_t i = 16u; i < 64u; i++) {
        uint32_t s0 = wsbr_sha256_rotr(w[i - 15u], 7) ^ wsbr_sha256_rotr(w[i - 15u], 18) ^
                      (w[i - 15u] >> 3);
        uint32_t s1 = wsbr_sha256_rotr(w[i - 2u], 17) ^ wsbr_sha256_rotr(w[i - 2u], 19) ^
                      (w[i - 2u] >> 10);
        w[i] = w[i - 16u] + s0 + w[i - 7u] + s1;
    }

    uint32_t a = ctx->state[0];
    uint32_t b = ctx->state[1];
    uint32_t c = ctx->state[2];
    uint32_t d = ctx->state[3];
    uint32_t e = ctx->state[4];
    uint32_t f = ctx->state[5];
    uint32_t g = ctx->state[6];
    uint32_t h = ctx->state[7];

    for (size_t i = 0; i < 64u; i++) {
        uint32_t s1 = wsbr_sha256_rotr(e, 6) ^ wsbr_sha256_rotr(e, 11) ^
                      wsbr_sha256_rotr(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + s1 + ch + wsbr_sha256_k[i] + w[i];
        uint32_t s0 = wsbr_sha256_rotr(a, 2) ^ wsbr_sha256_rotr(a, 13) ^
                      wsbr_sha256_rotr(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = s0 + maj;
        h = g;
        g = f;
        f = e;
        e = d + t1;
        d = c;
        c = b;
        b = a;
        a = t1 + t2;
    }

    ctx->state[0] += a;
    ctx->state[1] += b;
    ctx->state[2] += c;
    ctx->state[3] += d;
    ctx->state[4] += e;
    ctx->state[5] += f;
    ctx->state[6] += g;
    ctx->state[7] += h;
}

static void wsbr_sha256_update(struct wsbr_sha256_ctx *ctx, const void *data, size_t len)
{
    const uint8_t *cursor = (const uint8_t *)data;
    ctx->bit_count += (uint64_t)len * 8ull;
    while (len > 0u) {
        size_t room = 64u - ctx->buffer_used;
        size_t take = len < room ? len : room;
        memcpy(ctx->buffer + ctx->buffer_used, cursor, take);
        ctx->buffer_used += take;
        cursor += take;
        len -= take;
        if (ctx->buffer_used == 64u) {
            wsbr_sha256_compress(ctx, ctx->buffer);
            ctx->buffer_used = 0;
        }
    }
}

static void wsbr_sha256_final(struct wsbr_sha256_ctx *ctx, uint8_t out[32])
{
    uint64_t bit_count = ctx->bit_count;
    uint8_t padding = 0x80u;
    wsbr_sha256_update(ctx, &padding, 1u);
    uint8_t zero = 0u;
    while (ctx->buffer_used != 56u) {
        wsbr_sha256_update(ctx, &zero, 1u);
    }
    uint8_t length_bytes[8];
    for (size_t i = 0; i < 8u; i++) {
        length_bytes[i] = (uint8_t)(bit_count >> (56u - i * 8u));
    }
    ctx->bit_count = 0; /* the length block is not hashed as data */
    memcpy(ctx->buffer + ctx->buffer_used, length_bytes, 8u);
    ctx->buffer_used += 8u;
    wsbr_sha256_compress(ctx, ctx->buffer);
    ctx->buffer_used = 0;
    for (size_t i = 0; i < 8u; i++) {
        out[i * 4u] = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4u + 1u] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4u + 2u] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4u + 3u] = (uint8_t)ctx->state[i];
    }
}

/* ---------------------------------------------------------------------------
 * Procfs readers with the helper's test override, so one environment variable
 * drives both implementations in tests.
 * ------------------------------------------------------------------------- */
static const char *wsbr_proc_root(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv("MEMREDUCT_TEST_PROC_ROOT");
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return "/proc";
}

#define WSBR_PATH_MAX 4096u

static int wsbr_read_text_file(const char *path, char *buffer, size_t size)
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
            if (errno == EINTR) {
                continue;
            }
            (void)close(fd);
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

/* The mapping digest the helper will re-check: eligible = readable, private,
 * not a kernel-special [name] range, exactly scan_maps()'s filter. */
static int wsbr_scan_maps_digest(int64_t pid, uint64_t *out_digest)
{
    char path[WSBR_PATH_MAX];
    char buffer[262144u];
    if (snprintf(path, sizeof(path), "%s/%lld/maps", wsbr_proc_root(),
                 (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (wsbr_read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }

    uint64_t digest = WSBR_FNV_OFFSET;
    char *line = buffer;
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
        int fields = sscanf(line, "%lx-%lx %4s %*x %*s %lu%n",
                            &start_value, &end_value, perms, &inode_value, &consumed);
        if (fields == 4 && end_value > start_value) {
            const char *name = line + consumed;
            while (*name == ' ' || *name == '\t') {
                name++;
            }
            int special = (name[0] == '[');
            int shared = (perms[3] == 's');
            int readable = (perms[0] == 'r');
            if (readable && !shared && !special) {
                digest = wsbr_fnv1a64_u64(digest, (uint64_t)start_value);
                digest = wsbr_fnv1a64_u64(digest, (uint64_t)end_value);
            }
        }
        if (next == NULL) {
            break;
        }
        line = next + 1;
    }
    *out_digest = digest;
    return 0;
}

int64_t mr_wsbr_compute_identity(int64_t pid, uint8_t exe_sha256[32],
                                 uint64_t *mapping_digest)
{
    if (pid <= 1 || exe_sha256 == NULL || mapping_digest == NULL) {
        return -1;
    }
    char path[WSBR_PATH_MAX];
    char target[WSBR_PATH_MAX];
    if (snprintf(path, sizeof(path), "%s/%lld/exe", wsbr_proc_root(),
                 (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    ssize_t length = readlink(path, target, sizeof(target) - 1u);
    if (length <= 0) {
        return -1;
    }
    target[length] = '\0';

    struct wsbr_sha256_ctx ctx;
    wsbr_sha256_init(&ctx);
    wsbr_sha256_update(&ctx, target, (size_t)length);
    wsbr_sha256_final(&ctx, exe_sha256);

    if (wsbr_scan_maps_digest(pid, mapping_digest) != 0) {
        return -1;
    }
    return 0;
}

#ifdef MEMREDUCT_TESTING
int64_t mr_wsbr_test_mapping_digest(int64_t pid)
{
    uint64_t digest = 0;
    if (wsbr_scan_maps_digest(pid, &digest) != 0) {
        return -1;
    }
    return (int64_t)digest;
}
#endif

/* ---------------------------------------------------------------------------
 * Trusted-path checks — simplified mirror of async_crossproc.c: only the
 * helper binary and pkexec are verified here, each component opened with
 * O_NOFOLLOW and every parent directory required to be root-owned,
 * group/other-writable bits clear.
 * ------------------------------------------------------------------------- */
static int wsbr_trusted_owner_group_mode(const struct stat *info, uid_t owner,
                                         gid_t group, mode_t expected_mode,
                                         int exact_mode, int executable,
                                         int allow_test_owner)
{
    if (!S_ISREG(info->st_mode)) {
        return 0;
    }
    if (info->st_uid != owner || info->st_gid != group) {
        /* MEMREDUCT_TESTING only: a helper/pkexec path supplied through the
         * test overrides may be owned by the tester, so fixtures can exercise
         * the spawn chain without root. The override itself is the test
         * signal; production paths never set it. */
        if (!(allow_test_owner && info->st_uid == geteuid() &&
              info->st_gid == getegid())) {
            return 0;
        }
    }
    if ((info->st_mode & 0022) != 0) {
        return 0;
    }
    if (exact_mode && (info->st_mode & 07777) != expected_mode) {
        return 0;
    }
    if (executable && (info->st_mode & S_IXUSR) == 0) {
        return 0;
    }
    return 1;
}

static int wsbr_trusted_directory_fd(int fd, int allow_test_owner)
{
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISDIR(info.st_mode)) {
        return 0;
    }
    if ((info.st_mode & 0022) == 0 && info.st_uid == 0 && info.st_gid == 0) {
        return 1;
    }
    if (allow_test_owner && (info.st_mode & 0022) == 0 &&
        info.st_uid == geteuid() && info.st_gid == getegid()) {
        return 1;
    }
    /* /tmp is an allowed ancestor only because the sticky bit prevents users
     * from removing each other's entries; production ancestors are root-owned
     * and never rely on this. */
    return info.st_uid == 0 && info.st_gid == 0 && (info.st_mode & S_ISVTX) != 0 &&
           (info.st_mode & 0002) != 0;
}

static int wsbr_open_trusted_file(const char *path, mode_t expected_mode,
                                  int exact_mode, int require_executable,
                                  int allow_test_owner)
{
    if (path == NULL || path[0] != '/') {
        return -1;
    }
    size_t length = strnlen(path, (size_t)PATH_MAX);
    if (length == 0u || length >= (size_t)PATH_MAX) {
        return -1;
    }
    char copy[PATH_MAX];
    memcpy(copy, path, length + 1u);

    int directory = open("/", O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (directory < 0 || !wsbr_trusted_directory_fd(directory, allow_test_owner)) {
        if (directory >= 0) {
            (void)close(directory);
        }
        return -1;
    }

    char *component = copy + 1;
    for (;;) {
        if (*component == '\0' || strcmp(component, ".") == 0 ||
            strcmp(component, "..") == 0) {
            (void)close(directory);
            return -1;
        }
        char *slash = strchr(component, '/');
        int is_leaf = slash == NULL;
        if (slash != NULL) {
            *slash = '\0';
            if (*component == '\0') {
                (void)close(directory);
                return -1;
            }
        }
        if (!is_leaf) {
            int next = openat(directory, component,
                              O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
            if (next < 0 || !wsbr_trusted_directory_fd(next, allow_test_owner)) {
                if (next >= 0) {
                    (void)close(next);
                }
                (void)close(directory);
                return -1;
            }
            (void)close(directory);
            directory = next;
            component = slash + 1;
            continue;
        }

        int file = openat(directory, component,
                          O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
        (void)close(directory);
        if (file < 0) {
            return -1;
        }
        struct stat info;
        if (fstat(file, &info) != 0 ||
            !wsbr_trusted_owner_group_mode(&info, 0, 0, expected_mode,
                                           exact_mode, require_executable,
                                           allow_test_owner)) {
            (void)close(file);
            return -1;
        }
        return file;
    }
}

static const char *wsbr_helper_path(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv(MR_WSBR_HELPER_PATH_OVERRIDE);
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return MR_WSBR_HELPER_PATH;
}

static const char *wsbr_pkexec_path(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv(MR_WSBR_PKEXEC_PATH_OVERRIDE);
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return MR_WSBR_PKEXEC;
}

static const char *wsbr_policy_path(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv(MR_WSBR_POLICY_PATH_OVERRIDE);
    if (override != NULL && override[0] == '/') {
        return override;
    }
#endif
    return MR_WSBR_POLICY_PATH;
}

/* The installed helper must carry the exact protocol marker. An older install
 * is reported incompatible and is never executed. */
static int wsbr_helper_protocol_matches(int fd)
{
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size <= 0 ||
        (uint64_t)info.st_size > 64ull * 1024ull * 1024ull) {
        return 0;
    }
    /* Derived from the shared header so a protocol version bump cannot
     * desync the GUI-side scan from the helper-side constant. */
    static const char marker[] = MR_WORKINGSET_PROTOCOL_MARKER;
    unsigned char buffer[4096u + sizeof(marker)];
    size_t carry = 0u;
    off_t offset = 0;
    while ((uint64_t)offset < (uint64_t)info.st_size) {
        ssize_t got = pread(fd, buffer + carry, 4096u, offset);
        if (got < 0) {
            if (errno == EINTR) {
                continue;
            }
            return 0;
        }
        if (got == 0) {
            return 0;
        }
        size_t used = carry + (size_t)got;
        for (size_t index = 0u; index + sizeof(marker) - 1u <= used; index++) {
            if (memcmp(buffer + index, marker, sizeof(marker) - 1u) == 0) {
                return 1;
            }
        }
        carry = used < sizeof(marker) - 1u ? used : sizeof(marker) - 1u;
        memmove(buffer, buffer + used - carry, carry);
        offset += got;
    }
    return 0;
}

static int wsbr_test_paths_active(void)
{
#ifdef MEMREDUCT_TESTING
    const char *helper = getenv(MR_WSBR_HELPER_PATH_OVERRIDE);
    const char *pkexec = getenv(MR_WSBR_PKEXEC_PATH_OVERRIDE);
    return (helper != NULL && helper[0] == '/') ||
           (pkexec != NULL && pkexec[0] == '/');
#else
    return 0;
#endif
}

int64_t mr_wsbr_preflight(void)
{
    int allow_test_owner = wsbr_test_paths_active();
    int helper = wsbr_open_trusted_file(wsbr_helper_path(), 0755, 1, 0,
                                        allow_test_owner);
    if (helper < 0) {
        return MR_WSBR_PREFLIGHT_NEED_HELPER;
    }
    int matches = wsbr_helper_protocol_matches(helper);
    (void)close(helper);
    if (!matches) {
        return MR_WSBR_PREFLIGHT_HELPER_PROTOCOL;
    }
    int pkexec = wsbr_open_trusted_file(wsbr_pkexec_path(), 0, 0, 1,
                                        allow_test_owner);
    if (pkexec < 0) {
        return MR_WSBR_PREFLIGHT_NEED_PKEXEC;
    }
    (void)close(pkexec);
    /* R8-R1 (A6): the dedicated workingset Polkit action must be installed
     * AND its exec.path annotation must pin the exact helper path this
     * bridge spawns. A missing or stale policy would make pkexec fall
     * through to the generic exec fallback — a wider, unreviewed grant. */
    {
        FILE *policy = fopen(wsbr_policy_path(), "r");
        if (policy == NULL) {
            return MR_WSBR_PREFLIGHT_NEED_HELPER; /* policy absent == not installed */
        }
        char expected[512];
        int expected_len = snprintf(expected, sizeof(expected),
                                    "<annotate key=\"org.freedesktop.policykit.exec.path\">%s</annotate>",
                                    wsbr_helper_path());
        char needle[512];
        int found = 0;
        while (fgets(needle, sizeof(needle), policy) != NULL) {
            if (strstr(needle, expected) != NULL) {
                found = 1;
                break;
            }
        }
        (void)fclose(policy);
        if (!found || expected_len <= 0) {
            return MR_WSBR_PREFLIGHT_HELPER_PROTOCOL;
        }
    }
    return MR_WSBR_PREFLIGHT_READY;
}

int64_t mr_wsbr_enabled(void)
{
    return mr_workingset_gui_enabled();
}

/* ---------------------------------------------------------------------------
 * Selection snapshot — the scalar GUI contract.
 *
 * Zamak FFI moves scalars, so the 32-byte exe digest never crosses it. At
 * selection time the GUI pins one pid; the bridge derives start_time, uid,
 * the exe SHA-256 and the FNV-1a mapping digest into a static slot. At start
 * time every field is re-derived from /proc and compared against the slot —
 * the same fail-closed re-verification the helper performs again on its side,
 * so a process that changed between review and confirm is refused before
 * pkexec is ever launched.
 * ------------------------------------------------------------------------- */
static int64_t local_refusal; /* defined in the child-flight section below */

static struct {
    int64_t pid;
    int64_t start_time;
    int64_t uid;
    uint8_t exe_digest[32];
    uint64_t mapping_digest;
    int valid;
} wsbr_snapshot;

void mr_wsbr_snapshot_clear(void)
{
    wsbr_snapshot.valid = 0;
    wsbr_snapshot.pid = 0;
}

int64_t mr_wsbr_snapshot_select(int64_t pid)
{
    wsbr_snapshot.valid = 0;
    wsbr_snapshot.pid = 0;
    if (pid < 2) {
        return -1;
    }
    /* start_time: /proc/<pid>/stat field 22. */
    char path[WSBR_PATH_MAX];
    char buffer[8192];
    if (snprintf(path, sizeof(path), "%s/%lld/stat", wsbr_proc_root(),
                 (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (wsbr_read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    /* comm may contain spaces and parentheses; scan from its last ')'. */
    char *close_paren = strrchr(buffer, ')');
    if (close_paren == NULL) {
        return -1;
    }
    int64_t start_time = 0;
    {
        /* Fields after comm: state is field 3, start_time is field 22, so it
         * is the 20th token after the closing parenthesis. */
        char *cursor = close_paren + 1;
        int token = 1; /* state */
        while (*cursor == ' ' || *cursor == '\t') {
            cursor++;
        }
        while (*cursor != '\0' && token < 20) {
            if (*cursor == ' ' || *cursor == '\t') {
                token++;
                while (*cursor == ' ' || *cursor == '\t') {
                    cursor++;
                }
                continue;
            }
            cursor++;
        }
        if (token != 20 || *cursor == '\0') {
            return -1;
        }
        char *end = NULL;
        start_time = strtoll(cursor, &end, 10);
        if (end == cursor || start_time <= 0) {
            return -1;
        }
    }

    /* uid: the real uid from /proc/<pid>/status. */
    if (snprintf(path, sizeof(path), "%s/%lld/status", wsbr_proc_root(),
                 (long long)pid) >= (int)sizeof(path)) {
        return -1;
    }
    if (wsbr_read_text_file(path, buffer, sizeof(buffer)) != 0) {
        return -1;
    }
    int64_t uid = -1;
    {
        char *line = buffer;
        for (;;) {
            char *next = strchr(line, '\n');
            if (next != NULL) {
                *next = '\0';
            }
            if (strncmp(line, "Uid:", 4) == 0) {
                char *end = NULL;
                uid = strtoll(line + 4, &end, 10);
                break;
            }
            if (next == NULL) {
                break;
            }
            line = next + 1;
        }
    }
    if (uid <= 0) {
        return -1;
    }

    uint64_t mapping_digest = 0;
    uint8_t exe_digest[32];
    if (mr_wsbr_compute_identity(pid, exe_digest, &mapping_digest) != 0) {
        return -1;
    }

    wsbr_snapshot.pid = pid;
    wsbr_snapshot.start_time = start_time;
    wsbr_snapshot.uid = uid;
    memcpy(wsbr_snapshot.exe_digest, exe_digest, 32u);
    wsbr_snapshot.mapping_digest = mapping_digest;
    wsbr_snapshot.valid = 1;
    return 0;
}

/* Scalar readers for the confirmation panel. -1 when no snapshot is pinned. */
int64_t mr_wsbr_snapshot_pid(void)
{
    return wsbr_snapshot.valid ? wsbr_snapshot.pid : -1;
}

int64_t mr_wsbr_snapshot_start_time(void)
{
    return wsbr_snapshot.valid ? wsbr_snapshot.start_time : -1;
}

int64_t mr_wsbr_snapshot_uid(void)
{
    return wsbr_snapshot.valid ? wsbr_snapshot.uid : -1;
}

int64_t mr_wsbr_snapshot_mapping_digest(void)
{
    return wsbr_snapshot.valid ? (int64_t)wsbr_snapshot.mapping_digest : -1;
}

int64_t mr_wsbr_snapshot_start(int64_t max_bytes, int64_t max_batches,
                               int64_t reserve_bytes)
{
    if (!wsbr_snapshot.valid) {
        local_refusal = MR_WSBR_LOCAL_BAD_IDENTITY;
        return MR_WSBR_START_BAD_REQUEST;
    }
    /* Re-derive everything now; the slot's values were the reviewed ones. */
    int64_t start_time = 0;
    {
        char path[WSBR_PATH_MAX];
        char buffer[8192];
        if (snprintf(path, sizeof(path), "%s/%lld/stat", wsbr_proc_root(),
                     (long long)wsbr_snapshot.pid) >= (int)sizeof(path) ||
            wsbr_read_text_file(path, buffer, sizeof(buffer)) != 0) {
            return MR_WSBR_START_BAD_REQUEST; /* gone: refuse, never spawn */
        }
        char *close_paren = strrchr(buffer, ')');
        if (close_paren != NULL) {
            char *cursor = close_paren + 1;
            int token = 1;
            while (*cursor == ' ' || *cursor == '\t') {
                cursor++;
            }
            while (*cursor != '\0' && token < 20) {
                if (*cursor == ' ' || *cursor == '\t') {
                    token++;
                    while (*cursor == ' ' || *cursor == '\t') {
                        cursor++;
                    }
                    continue;
                }
                cursor++;
            }
            if (token == 20 && *cursor != '\0') {
                char *end = NULL;
                start_time = strtoll(cursor, &end, 10);
            }
        }
    }
    uint8_t exe_digest[32];
    uint64_t mapping_digest = 0;
    if (start_time != wsbr_snapshot.start_time ||
        mr_wsbr_compute_identity(wsbr_snapshot.pid, exe_digest,
                                 &mapping_digest) != 0 ||
        memcmp(exe_digest, wsbr_snapshot.exe_digest, 32u) != 0 ||
        mapping_digest != wsbr_snapshot.mapping_digest) {
        local_refusal = MR_WSBR_LOCAL_BAD_IDENTITY;
        return MR_WSBR_START_BAD_REQUEST;
    }
    return mr_wsbr_start(wsbr_snapshot.pid, wsbr_snapshot.start_time,
                         wsbr_snapshot.uid, wsbr_snapshot.exe_digest,
                         wsbr_snapshot.mapping_digest,
                         wsbr_snapshot.mapping_digest,
                         max_bytes, max_batches, reserve_bytes);
}

/* ---------------------------------------------------------------------------
 * One child in flight. The request goes to the child's stdin; the reply comes
 * back on stdout, drained without blocking so the helper never stalls on a
 * full pipe while the GUI is drawing.
 * ------------------------------------------------------------------------- */
static pid_t child_pid = -1;
static int child_stdin = -1;
static int child_stdout = -1;
static int request_sent;
static int cancel_requested;

static unsigned char output_buffer[MR_WSBR_REPLY_BYTES_MAX];
static size_t output_used;
static int output_overflowed;

static int64_t last_exit_code = -1;
static int64_t last_signal;
static struct mr_workingset_reply last_reply;
static int have_reply;

static void wsbr_reset_last_result(void)
{
    memset(&last_reply, 0, sizeof(last_reply));
    have_reply = 0;
    output_used = 0;
    output_overflowed = 0;
    last_exit_code = -1;
    last_signal = 0;
    request_sent = 0;
}

static void wsbr_close_child_fds(void)
{
    if (child_stdin >= 0) {
        (void)close(child_stdin);
        child_stdin = -1;
    }
    if (child_stdout >= 0) {
        (void)close(child_stdout);
        child_stdout = -1;
    }
}

static void wsbr_drain_output(void)
{
    if (child_stdout < 0) {
        return;
    }
    for (;;) {
        if (output_used >= sizeof(output_buffer)) {
            output_overflowed = 1;
            return;
        }
        ssize_t got = read(child_stdout, output_buffer + output_used,
                           sizeof(output_buffer) - output_used);
        if (got > 0) {
            output_used += (size_t)got;
            continue;
        }
        if (got == 0) {
            return;
        }
        if (errno == EINTR) {
            continue;
        }
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            return;
        }
        return;
    }
}

/* ---------------------------------------------------------------------------
 * Local refusals.
 * ------------------------------------------------------------------------- */
int64_t mr_wsbr_local_refusal(void)
{
    return local_refusal;
}

static const char *wsbr_local_refusal_name(int64_t reason)
{
    switch (reason) {
        case MR_WSBR_LOCAL_BAD_PID: return "bad_pid";
        case MR_WSBR_LOCAL_BAD_START_TIME: return "bad_start_time";
        case MR_WSBR_LOCAL_BAD_BUDGET: return "bad_budget";
        case MR_WSBR_LOCAL_NOT_INSTALLED: return "not_installed";
        case MR_WSBR_LOCAL_NOT_ENABLED: return "not_enabled";
        case MR_WSBR_LOCAL_BAD_IDENTITY: return "bad_identity";
        case MR_WSBR_LOCAL_HELPER_PROTOCOL: return "helper_protocol";
        case MR_WSBR_LOCAL_BAD_DIGEST: return "bad_digest";
        default: return "none";
    }
}

/* Kept for GUI symmetry with async_crossproc; the wsbr protocol carries no
 * request id, so the token is "none" unless a refusal was recorded. */
const char *mr_wsbr_local_refusal_name(void)
{
    return wsbr_local_refusal_name(local_refusal);
}

/* ---------------------------------------------------------------------------
 * Start.
 * ------------------------------------------------------------------------- */
int64_t mr_wsbr_start(int64_t pid, int64_t start_time, int64_t uid,
                      const uint8_t *exe_digest, uint64_t scope_hash,
                      uint64_t region_digest, int64_t max_bytes,
                      int64_t max_batches, int64_t reserve_bytes)
{
    local_refusal = MR_WSBR_LOCAL_NONE;

    if (child_pid > 0) {
        local_refusal = MR_WSBR_LOCAL_BAD_PID;
        return MR_WSBR_START_BUSY;
    }
    wsbr_reset_last_result();
    cancel_requested = 0;

    /* Input validation first, so every refusal reason is deterministic and
     * testable regardless of which gate translation unit is linked. The
     * capability check below still makes the whole path unreachable in a
     * default build, because it fires before preflight and before spawn. */
    if (pid < 2) {
        local_refusal = MR_WSBR_LOCAL_BAD_PID;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (start_time <= 0) {
        local_refusal = MR_WSBR_LOCAL_BAD_START_TIME;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (uid <= 0 || uid > (int64_t)UINT32_MAX) {
        local_refusal = MR_WSBR_LOCAL_BAD_IDENTITY;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (exe_digest == NULL) {
        local_refusal = MR_WSBR_LOCAL_BAD_DIGEST;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (scope_hash == 0u || region_digest == 0u) {
        /* The helper refuses a request without at least one mapping digest,
         * and the bridge always sends both as the same reviewed value. */
        local_refusal = MR_WSBR_LOCAL_BAD_DIGEST;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (scope_hash != region_digest) {
        local_refusal = MR_WSBR_LOCAL_BAD_DIGEST;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (max_bytes <= 0 || max_bytes > MR_WSBR_MAX_BYTES_HARD) {
        local_refusal = MR_WSBR_LOCAL_BAD_BUDGET;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (max_batches <= 0 || max_batches > MR_WSBR_MAX_BATCHES) {
        local_refusal = MR_WSBR_LOCAL_BAD_BUDGET;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (reserve_bytes < 0) {
        local_refusal = MR_WSBR_LOCAL_BAD_BUDGET;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (mr_workingset_gui_enabled() == 0) {
        local_refusal = MR_WSBR_LOCAL_NOT_ENABLED;
        return MR_WSBR_START_BAD_REQUEST;
    }

    int64_t preflight = mr_wsbr_preflight();
    if (preflight == MR_WSBR_PREFLIGHT_NEED_HELPER ||
        preflight == MR_WSBR_PREFLIGHT_NEED_PKEXEC) {
        local_refusal = MR_WSBR_LOCAL_NOT_INSTALLED;
        return MR_WSBR_START_BAD_REQUEST;
    }
    if (preflight == MR_WSBR_PREFLIGHT_HELPER_PROTOCOL) {
        local_refusal = MR_WSBR_LOCAL_HELPER_PROTOCOL;
        return MR_WSBR_START_BAD_REQUEST;
    }

    struct mr_workingset_request request;
    memset(&request, 0, sizeof(request));
    request.protocol = (uint32_t)MR_WORKINGSET_PROTOCOL_VERSION;
    request.action = (uint32_t)MR_WS_ACTION_PROCESS;
    request.pid = pid;
    request.start_time = start_time;
    request.caller_uid = (uint32_t)uid;
    memcpy(request.exe_digest, exe_digest, 32u);
    request.exe_digest_valid = 1u;
    request.scope_hash = scope_hash;
    request.region_digest = region_digest;
    request.max_bytes = (uint64_t)max_bytes;
    request.max_batches = (uint32_t)max_batches;
    request.reserve_bytes = (uint32_t)reserve_bytes;

    int req_pipe[2] = { -1, -1 };
    int out_pipe[2] = { -1, -1 };
    if (pipe2(req_pipe, O_CLOEXEC) != 0 || pipe2(out_pipe, O_CLOEXEC) != 0) {
        if (req_pipe[0] >= 0) {
            (void)close(req_pipe[0]);
            (void)close(req_pipe[1]);
        }
        if (out_pipe[0] >= 0) {
            (void)close(out_pipe[0]);
            (void)close(out_pipe[1]);
        }
        return MR_WSBR_START_LAUNCH_FAILED;
    }

    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0 ||
        posix_spawn_file_actions_adddup2(&actions, req_pipe[0], STDIN_FILENO) != 0 ||
        posix_spawn_file_actions_adddup2(&actions, out_pipe[1], STDOUT_FILENO) != 0) {
        (void)posix_spawn_file_actions_destroy(&actions);
        (void)close(req_pipe[0]);
        (void)close(req_pipe[1]);
        (void)close(out_pipe[0]);
        (void)close(out_pipe[1]);
        return MR_WSBR_START_LAUNCH_FAILED;
    }

    /* Literal argv: one fixed helper path, one fixed verb. No shell. */
    const char *const args[] = { wsbr_helper_path(), "--request", NULL };

    pid_t spawned = -1;
    int spawn_status = posix_spawn(&spawned, wsbr_pkexec_path(), &actions, NULL,
                                   (char *const *)args, environ);
    (void)posix_spawn_file_actions_destroy(&actions);
    (void)close(req_pipe[0]);
    (void)close(out_pipe[1]);
    if (spawn_status != 0) {
        (void)close(req_pipe[1]);
        (void)close(out_pipe[0]);
        return MR_WSBR_START_LAUNCH_FAILED;
    }

    child_pid = spawned;
    child_stdin = req_pipe[1];
    child_stdout = out_pipe[0];
    int flags = fcntl(child_stdout, F_GETFL, 0);
    if (flags >= 0) {
        (void)fcntl(child_stdout, F_SETFL, flags | O_NONBLOCK);
    }

    /* Write the one request, then close stdin: the helper reads exactly
     * sizeof(request) bytes and never blocks again. A failed write is kept as
     * a poll-time classification problem (the child will exit non-zero with
     * an empty stdout), never retried. */
    const unsigned char *cursor = (const unsigned char *)&request;
    size_t total = sizeof(request);
    size_t sent = 0;
    int write_failed = 0;
    while (sent < total) {
        ssize_t n = write(child_stdin, cursor + sent, total - sent);
        if (n == -1) {
            if (errno == EINTR) {
                continue;
            }
            write_failed = 1;
            break;
        }
        sent += (size_t)n;
    }
    (void)close(child_stdin);
    child_stdin = -1;
    request_sent = !write_failed && sent == total;

    return MR_WSBR_START_OK;
}

/* ---------------------------------------------------------------------------
 * Poll and classification.
 * ------------------------------------------------------------------------- */
static int64_t wsbr_classify_reply(int exit_code, int signaled, int signal_value)
{
    if (output_overflowed) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    if (signaled) {
        return cancel_requested ? MR_WSBR_POLL_CANCELLED_UNKNOWN
                                : MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    /* pkexec exits 126 when authorization is dismissed and 127 when it cannot
     * authorize or launch the helper. */
    if (exit_code == 126) {
        return MR_WSBR_POLL_AUTH_CANCELLED;
    }
    if (exit_code == 127) {
        return MR_WSBR_POLL_AUTH_FAILED;
    }
    if (output_used < sizeof(struct mr_workingset_reply) ||
        output_used > sizeof(struct mr_workingset_reply)) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    if (!request_sent) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }

    struct mr_workingset_reply parsed;
    memcpy(&parsed, output_buffer, sizeof(parsed));
    if (parsed.protocol != (uint32_t)MR_WORKINGSET_PROTOCOL_VERSION) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    /* Exit code and reply must agree: 0 means the helper reported OK, 1 means
     * it reported a failure after writing the reply. Anything else with a full
     * struct on stdout is a broken chain, not a weaker answer. */
    if (exit_code == 0 && parsed.status != (uint32_t)MR_WS_OK) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    if (exit_code == 1 && parsed.status == (uint32_t)MR_WS_OK) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    if (exit_code != 0 && exit_code != 1) {
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }

    last_reply = parsed;
    have_reply = 1;
    switch ((int)parsed.status) {
        case MR_WS_OK: return MR_WSBR_POLL_ACCEPTED;
        case MR_WS_PARTIAL: return MR_WSBR_POLL_PARTIAL;
        case MR_WS_BAD_REQUEST: return MR_WSBR_POLL_BAD_REQUEST;
        case MR_WS_WRONG_OWNER: return MR_WSBR_POLL_WRONG_OWNER;
        case MR_WS_TARGET_GONE: return MR_WSBR_POLL_TARGET_GONE;
        case MR_WS_IDENTITY_CHANGED: return MR_WSBR_POLL_IDENTITY_CHANGED;
        case MR_WS_NOT_DELEGATED:
        case MR_WS_UNSUPPORTED_KERNEL: return MR_WSBR_POLL_UNSUPPORTED;
        case MR_WS_BUDGET_REFUSED: return MR_WSBR_POLL_BUDGET_REFUSED;
        case MR_WS_PRESSURE_REFUSED: return MR_WSBR_POLL_PRESSURE_REFUSED;
        case MR_WS_IO_ERROR: return MR_WSBR_POLL_IO_ERROR;
        default: return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }
    (void)signal_value;
}

int64_t mr_wsbr_poll(void)
{
    if (child_pid <= 0) {
        return MR_WSBR_POLL_IDLE;
    }

    wsbr_drain_output();

    int status = 0;
    pid_t result = waitpid(child_pid, &status, WNOHANG);
    if (result == 0) {
        return MR_WSBR_POLL_RUNNING;
    }
    if (result < 0) {
        if (errno == EINTR) {
            return MR_WSBR_POLL_RUNNING;
        }
        /* The child vanished without being reaped by us. */
        child_pid = -1;
        wsbr_close_child_fds();
        return MR_WSBR_POLL_OUTCOME_UNKNOWN;
    }

    int signaled = WIFSIGNALED(status);
    int signal_value = signaled ? WTERMSIG(status) : 0;
    int exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    last_exit_code = exit_code;
    last_signal = signal_value;

    /* Final drain after EOF, then reap the bookkeeping. */
    wsbr_drain_output();
    wsbr_close_child_fds();
    child_pid = -1;

    return wsbr_classify_reply(exit_code, signaled, signal_value);
}

int64_t mr_wsbr_cancel(void)
{
    if (child_pid <= 0) {
        return 1;
    }
    cancel_requested = 1;
    if (kill(child_pid, SIGTERM) != 0 && errno != ESRCH) {
        cancel_requested = 0;
        return 1;
    }
    return 0;
}

/* ---------------------------------------------------------------------------
 * Result accessors. All valid only after a terminal poll value; before that
 * they read 0 and must not be shown.
 * ------------------------------------------------------------------------- */
int64_t mr_wsbr_result_status(void)
{
    return have_reply ? (int64_t)last_reply.status : 0;
}

int64_t mr_wsbr_result_requested_bytes(void)
{
    return have_reply ? (int64_t)last_reply.requested_bytes : 0;
}

int64_t mr_wsbr_result_advised_bytes(void)
{
    return have_reply ? (int64_t)last_reply.advised_bytes : 0;
}

int64_t mr_wsbr_result_accepted_bytes(void)
{
    return have_reply ? (int64_t)last_reply.accepted_bytes : 0;
}

int64_t mr_wsbr_result_batches_attempted(void)
{
    return have_reply ? (int64_t)last_reply.batches_attempted : 0;
}

int64_t mr_wsbr_result_batches_accepted(void)
{
    return have_reply ? (int64_t)last_reply.batches_accepted : 0;
}

int64_t mr_wsbr_result_batches_rejected(void)
{
    return have_reply ? (int64_t)last_reply.batches_rejected : 0;
}

int64_t mr_wsbr_result_mem_available_before_kib(void)
{
    return have_reply ? (int64_t)last_reply.mem_available_before_kib : 0;
}

/* R8-R1 (A2): 0 when that reading FAILED (show "unavailable", never "0 KiB"). */
int64_t mr_wsbr_result_mem_available_before_valid(void)
{
    return have_reply ? (int64_t)last_reply.mem_available_before_valid : 0;
}

int64_t mr_wsbr_result_mem_available_after_kib(void)
{
    return have_reply ? (int64_t)last_reply.mem_available_after_kib : 0;
}

int64_t mr_wsbr_result_mem_available_after_valid(void)
{
    return have_reply ? (int64_t)last_reply.mem_available_after_valid : 0;
}

int64_t mr_wsbr_result_psi_before_centi(void)
{
    return have_reply ? (int64_t)last_reply.psi_some_avg300_before_centi : 0;
}

int64_t mr_wsbr_result_psi_after_centi(void)
{
    return have_reply ? (int64_t)last_reply.psi_some_avg300_after_centi : 0;
}

int64_t mr_wsbr_result_stopped_by_pressure(void)
{
    return have_reply ? (int64_t)last_reply.stopped_by_pressure : 0;
}

int64_t mr_wsbr_result_pressure_reason(void)
{
    return have_reply ? (int64_t)last_reply.pressure_reason : 0;
}

int64_t mr_wsbr_result_error_code(void)
{
    return have_reply ? last_reply.error_code : 0;
}

/* R8-R1 (A4): the approved, non-zero production reserve the GUI passes to
 * the helper (which enforces the same floor itself — a caller cannot waive
 * it by passing 0). */
int64_t mr_workingset_reserve_bytes(void)
{
    return (int64_t)MR_WORKSET_RESERVE_FLOOR_BYTES;
}

int64_t mr_wsbr_result_exit_code(void)
{
    return last_exit_code;
}

int64_t mr_wsbr_result_signal(void)
{
    return last_signal;
}
