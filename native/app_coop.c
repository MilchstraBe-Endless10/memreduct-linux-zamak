/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 Agent B / R9.2: cooperative release adapter — implementation.
 * See app_coop.h for the identity/authorization contract.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "app_coop.h"

#define MR_COOP_PROBE_TIMEOUT_MS 1000
#define MR_COOP_IO_TIMEOUT_MS 2000

/* All cooperative socket deadlines are computed against CLOCK_MONOTONIC:
 * a wall-clock (CLOCK_REALTIME) jump — NTP step, manual date change, VM
 * pause — would otherwise extend or collapse the timeout unpredictably.
 * poll(2) itself is already monotonic in the kernel; the explicit absolute
 * deadline below keeps the send/recv loops honest across retries. */
static int64_t mr_coop_now_monotonic_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int64_t mr_coop_deadline_after_ms(int timeout_ms)
{
    int limit = timeout_ms > 0 ? timeout_ms : MR_COOP_IO_TIMEOUT_MS;
    return mr_coop_now_monotonic_ms() + limit;
}

static int default_dir(char *buf, size_t n)
{
    const char *xdg = getenv(MR_COOP_DEFAULT_DIR_ENV);
    if (!xdg || xdg[0] != '/') {
        if (n > 0) buf[0] = '\0';
        return -1;
    }
    int wrote = snprintf(buf, n, "%s/%s", xdg, MR_COOP_DIRNAME);
    if (wrote < 0 || (size_t)wrote >= n) {
        if (n > 0) buf[0] = '\0';
        return -1;
    }
    return 0;
}

int mr_coop_scope_name_valid(const char *scope_name)
{
    if (!scope_name || !scope_name[0]) return 0;
    size_t len = strlen(scope_name);
    if (len > MR_COOP_MAX_SCOPE_NAME) return 0;
    /* No hidden names / "." / ".." and no path separators. */
    if (scope_name[0] == '.') return 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)scope_name[i];
        if (c < 0x21 || c == 0x7f) return 0;
        if (c == '/') return 0;
        /* systemd cgroup app-scope names include letters, digits, '.', '-',
         * '_', ':', '@', '+' and '\xHH' escapes (backslash). */
        if (!(isalnum(c) || strchr("._:@+\\-", (int)c) != NULL)) return 0;
    }
    if (!strcmp(scope_name, ".") || !strcmp(scope_name, "..")) return 0;
    return 1;
}

/* Open the coop directory without following a final symlink and require a
 * real directory owned by the expected uid with no group/other access. */
static enum mr_coop_state open_coop_dir(const char *dir_override,
                                        uint64_t expected_uid,
                                        int *out_fd)
{
    char dir[PATH_MAX];
    const char *path = dir_override;
    if (!path) {
        if (default_dir(dir, sizeof(dir)) != 0)
            return MR_COOP_STATE_NONE;
        path = dir;
    }
    if (!path || !path[0]) return MR_COOP_STATE_NONE;
    /* dir_override is a test/CLI affordance only: a relative path would be
     * resolved against the process CWD, which no caller controls reliably.
     * Reject anything that is not an absolute path (fail-closed). */
    if (path[0] != '/') return MR_COOP_STATE_UNSAFE;

    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        if (errno == ENOENT || errno == ENOTDIR) return MR_COOP_STATE_NONE;
        return MR_COOP_STATE_UNSAFE;
    }
    struct stat st;
    if (fstat(fd, &st) != 0) {
        close(fd);
        return MR_COOP_STATE_UNSAFE;
    }
    if (!S_ISDIR(st.st_mode) || (uint64_t)st.st_uid != expected_uid ||
        (st.st_mode & 0077) != 0) {
        close(fd);
        return MR_COOP_STATE_UNSAFE;
    }
    *out_fd = fd;
    return MR_COOP_STATE_AUTHORIZED; /* directory checks passed */
}

/* Check that /proc/<pid>/cgroup (or proc_root override) places the peer
 * process in the exact systemd user app scope for this user + scope name. */
static int peer_in_scope(pid_t pid, const char *proc_root,
                         uint64_t expected_uid, const char *scope_name)
{
    if (pid <= 0) return 0;
    const char *root = (proc_root && proc_root[0]) ? proc_root : "/proc";
    char path[PATH_MAX];
    int wrote = snprintf(path, sizeof(path), "%s/%ld/cgroup", root, (long)pid);
    if (wrote < 0 || (size_t)wrote >= sizeof(path)) return 0;

    char expected[PATH_MAX];
    wrote = snprintf(expected, sizeof(expected),
                     "/user.slice/user-%llu.slice/user@%llu.service/app.slice/%s",
                     (unsigned long long)expected_uid,
                     (unsigned long long)expected_uid, scope_name);
    if (wrote < 0 || (size_t)wrote >= sizeof(expected)) return 0;
    size_t exp_len = strlen(expected);

    FILE *f = fopen(path, "re");
    if (!f) return 0;
    char line[4096];
    int match = 0;
    while (fgets(line, sizeof(line), f) != NULL) {
        char *first = strchr(line, ':');
        if (!first) continue;
        char *second = strchr(first + 1, ':');
        if (!second) continue;
        char *cg_path = second + 1;
        char *nl = strchr(cg_path, '\n');
        if (nl) *nl = '\0';
        if (!strcmp(cg_path, expected) ||
            (!strncmp(cg_path, expected, exp_len) &&
             cg_path[exp_len] == '/')) {
            match = 1;
            break;
        }
    }
    fclose(f);
    return match;
}

static enum mr_coop_state map_connect_errno(int err)
{
    switch (err) {
    case ECONNREFUSED:
    case ENOENT:
        return MR_COOP_STATE_STALE;       /* socket file without a listener */
    case ENOTSOCK:
        return MR_COOP_STATE_NOT_SOCKET;
    case EACCES:
    case EPERM:
    case ELOOP:
        return MR_COOP_STATE_UNSAFE;
    default:
        return MR_COOP_STATE_STALE;       /* not confirmed as listening */
    }
}

/* Connect to <dirfd>/<scope_name>.sock, then prove the listener identity via
 * SO_PEERCRED and its /proc cgroup membership. The fd is returned ONLY when
 * the endpoint is authorized; no protocol bytes are written here. */
static enum mr_coop_state connect_verified(int dir_fd,
                                           const char *scope_name,
                                           uint64_t expected_uid,
                                           const char *proc_root,
                                           int timeout_ms,
                                           int *out_fd)
{
    if (out_fd) *out_fd = -1;
    if (!mr_coop_scope_name_valid(scope_name))
        return MR_COOP_STATE_UNSAFE;

    char fname[MR_COOP_MAX_SCOPE_NAME + 8];
    int wrote = snprintf(fname, sizeof(fname), "%s.sock", scope_name);
    if (wrote < 0 || (size_t)wrote >= sizeof(fname))
        return MR_COOP_STATE_UNSAFE;

    struct stat st;
    if (fstatat(dir_fd, fname, &st, AT_SYMLINK_NOFOLLOW) != 0) {
        if (errno == ENOENT) return MR_COOP_STATE_NONE;
        return MR_COOP_STATE_UNSAFE;
    }
    if (!S_ISSOCK(st.st_mode)) return MR_COOP_STATE_NOT_SOCKET;
    if ((uint64_t)st.st_uid != expected_uid) return MR_COOP_STATE_UNSAFE;

    /* Resolve the file through the already-opened directory fd so a renamed
     * or replaced directory path cannot redirect the connect(). Identity is
     * still decided only by post-connect credentials below. */
    char cpath[sizeof(((struct sockaddr_un *)0)->sun_path)];
    wrote = snprintf(cpath, sizeof(cpath), "/proc/self/fd/%d/%s", dir_fd, fname);
    if (wrote < 0 || (size_t)wrote >= sizeof(cpath))
        return MR_COOP_STATE_UNSAFE;

    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return MR_COOP_STATE_UNSAFE;

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    memcpy(addr.sun_path, cpath, (size_t)wrote + 1);

    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        int err = errno;
        if (err == EINPROGRESS || err == EAGAIN) {
            struct pollfd p = { fd, POLLOUT, 0 };
            int pr = poll(&p, 1, timeout_ms > 0 ? timeout_ms : MR_COOP_PROBE_TIMEOUT_MS);
            if (pr <= 0) {
                close(fd);
                return MR_COOP_STATE_STALE;
            }
            int soerr = 0;
            socklen_t sl = sizeof(soerr);
            if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &sl) != 0) {
                soerr = errno;
            }
            if (soerr != 0) {
                close(fd);
                return map_connect_errno(soerr);
            }
        } else {
            close(fd);
            return map_connect_errno(err);
        }
    }

    /* Authoritative identity check: post-connect peer credentials. */
    struct ucred cred;
    socklen_t cred_len = sizeof(cred);
    memset(&cred, 0, sizeof(cred));
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &cred_len) != 0 ||
        cred_len != sizeof(cred) || cred.pid <= 0 ||
        (uint64_t)cred.uid != expected_uid ||
        !peer_in_scope(cred.pid, proc_root, expected_uid, scope_name)) {
        close(fd);
        return MR_COOP_STATE_UNVERIFIED;
    }

    if (out_fd) *out_fd = fd;
    else close(fd);
    return MR_COOP_STATE_AUTHORIZED;
}

/* Send the whole buffer on a non-blocking socket. Every byte crosses the
 * kernel with MSG_NOSIGNAL so a peer that closes mid-write can never raise
 * SIGPIPE (we do not install a SIGPIPE handler — a crashed cooperative app
 * must not kill the scheduler). The absolute CLOCK_MONOTONIC deadline bounds
 * the total call, not any single poll. */
static int write_all_timeout(int fd, const char *buf, size_t len, int timeout_ms)
{
    size_t off = 0;
    const int64_t deadline = mr_coop_deadline_after_ms(timeout_ms);
    while (off < len) {
        if (mr_coop_now_monotonic_ms() >= deadline) return -1;
        ssize_t n = send(fd, buf + off, len - off, MSG_NOSIGNAL);
        if (n > 0) {
            off += (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            int64_t now = mr_coop_now_monotonic_ms();
            if (now >= deadline) return -1;
            int64_t remain = deadline - now;
            struct pollfd p = { fd, POLLOUT, 0 };
            int pr = poll(&p, 1,
                          remain > INT_MAX ? INT_MAX : (int)remain);
            if (pr < 0 && errno != EINTR) return -1;
            continue;
        }
        return -1;
    }
    return 0;
}

/* Receive one \n-terminated reply line on a non-blocking socket with
 * MSG_NOSIGNAL (recv on a stream socket can also raise SIGPIPE on some
 * paths; keep the rule uniform). Same absolute CLOCK_MONOTONIC deadline. */
static ssize_t read_reply_timeout(int fd, char *buf, size_t cap, int timeout_ms)
{
    size_t used = 0;
    const int64_t deadline = mr_coop_deadline_after_ms(timeout_ms);
    while (used < cap - 1) {
        int64_t now = mr_coop_now_monotonic_ms();
        if (now >= deadline) break;
        int64_t remain = deadline - now;
        struct pollfd p = { fd, POLLIN, 0 };
        int pr = poll(&p, 1, remain > INT_MAX ? INT_MAX : (int)remain);
        if (pr < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (pr == 0) break; /* deadline reached */
        ssize_t n = recv(fd, buf + used, cap - 1 - used, MSG_NOSIGNAL);
        if (n > 0) {
            used += (size_t)n;
            if (memchr(buf, '\n', used)) break;
            continue;
        }
        if (n == 0) break; /* peer closed: treat as incomplete */
        if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)
            continue;
        return -1;
    }
    buf[used] = '\0';
    return (ssize_t)used;
}

enum mr_coop_state mr_coop_probe_scope(const char *scope_name,
                                       const char *dir_override,
                                       uint64_t expected_uid,
                                       const char *proc_root)
{
    if (!mr_coop_scope_name_valid(scope_name))
        return MR_COOP_STATE_UNSAFE;
    int dfd = -1;
    enum mr_coop_state dstate = open_coop_dir(dir_override, expected_uid, &dfd);
    if (dstate != MR_COOP_STATE_AUTHORIZED)
        return dstate;
    enum mr_coop_state state =
        connect_verified(dfd, scope_name, expected_uid, proc_root,
                         MR_COOP_PROBE_TIMEOUT_MS, NULL);
    close(dfd);
    return state;
}

int mr_coop_scan(const char *dir_override,
                 uint64_t expected_uid,
                 const char *proc_root,
                 struct mr_coop_summary *out)
{
    if (!out) return -1;
    memset(out, 0, sizeof(*out));
    int dfd = -1;
    enum mr_coop_state dstate = open_coop_dir(dir_override, expected_uid, &dfd);
    if (dstate != MR_COOP_STATE_AUTHORIZED)
        return 0;
    DIR *d = fdopendir(dfd);
    if (!d) {
        close(dfd);
        return 0;
    }
    out->directory_secure = 1;
    int scan_fd = dirfd(d);
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
        out->entries++;
        size_t len = strlen(e->d_name);
        if (len <= 5 || strcmp(e->d_name + len - 5, ".sock") != 0)
            continue;
        out->sock_named++;
        size_t slen = len - 5;
        if (slen > MR_COOP_MAX_SCOPE_NAME) {
            out->unsafe++;
            continue;
        }
        char scope[MR_COOP_MAX_SCOPE_NAME + 1];
        memcpy(scope, e->d_name, slen);
        scope[slen] = '\0';
        if (!mr_coop_scope_name_valid(scope)) {
            out->unsafe++;
            continue;
        }
        struct stat st;
        if (fstatat(scan_fd, e->d_name, &st, AT_SYMLINK_NOFOLLOW) != 0) {
            out->unsafe++;
            continue;
        }
        if (!S_ISSOCK(st.st_mode)) {
            out->not_socket++;
            continue;
        }
        out->real_sockets++;
        int cfd = -1;
        enum mr_coop_state state =
            connect_verified(scan_fd, scope, expected_uid, proc_root,
                             MR_COOP_PROBE_TIMEOUT_MS, &cfd);
        if (cfd >= 0) close(cfd);
        switch (state) {
        case MR_COOP_STATE_AUTHORIZED:
            out->authorized++;
            out->listening++;
            break;
        case MR_COOP_STATE_UNVERIFIED:
            out->unverified++;
            out->listening++;
            break;
        case MR_COOP_STATE_STALE:
            out->stale++;
            break;
        case MR_COOP_STATE_NOT_SOCKET:
            out->not_socket++;
            break;
        case MR_COOP_STATE_UNSAFE:
            out->unsafe++;
            break;
        default:
            break;
        }
    }
    closedir(d);
    return 0;
}

int mr_coop_any_app_authorized(const char *dir_override,
                               uint64_t expected_uid,
                               const char *proc_root)
{
    struct mr_coop_summary sum;
    if (mr_coop_scan(dir_override, expected_uid, proc_root, &sum) != 0)
        return 0;
    return sum.authorized > 0 ? 1 : 0;
}

int64_t mr_coop_request_trim_verified(const char *scope_name,
                                      const char *dir_override,
                                      uint64_t expected_uid,
                                      const char *proc_root,
                                      int timeout_ms,
                                      enum mr_coop_outcome *outcome)
{
    if (outcome) *outcome = MR_COOP_UNREACHABLE;
    if (!mr_coop_scope_name_valid(scope_name)) {
        if (outcome) *outcome = MR_COOP_UNVERIFIED;
        return -1;
    }
    int dfd = -1;
    enum mr_coop_state dstate = open_coop_dir(dir_override, expected_uid, &dfd);
    if (dstate != MR_COOP_STATE_AUTHORIZED) {
        if (outcome)
            *outcome = dstate == MR_COOP_STATE_UNSAFE
                           ? MR_COOP_UNVERIFIED
                           : MR_COOP_UNREACHABLE;
        return -1;
    }
    int fd = -1;
    enum mr_coop_state state =
        connect_verified(dfd, scope_name, expected_uid, proc_root,
                         timeout_ms > 0 ? timeout_ms : 2000, &fd);
    close(dfd);
    if (state != MR_COOP_STATE_AUTHORIZED || fd < 0) {
        if (fd >= 0) close(fd);
        if (outcome)
            *outcome = (state == MR_COOP_STATE_NOT_SOCKET ||
                        state == MR_COOP_STATE_UNSAFE ||
                        state == MR_COOP_STATE_UNVERIFIED)
                           ? MR_COOP_UNVERIFIED
                           : MR_COOP_UNREACHABLE;
        return -1;
    }

    const char req[] = "TRIM\n";
    if (write_all_timeout(fd, req, sizeof(req) - 1, timeout_ms) != 0) {
        close(fd);
        if (outcome) *outcome = MR_COOP_UNREACHABLE;
        return -1;
    }

    char reply[256];
    ssize_t got = read_reply_timeout(fd, reply, sizeof(reply), timeout_ms);
    close(fd);
    if (got < 0) {
        if (outcome) *outcome = MR_COOP_UNREACHABLE;
        return -1;
    }

    long long bytes = -1;
    if (!strncmp(reply, "TRIMMED ", 8)) {
        if (sscanf(reply, "TRIMMED %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_RETURNED_PHYSICAL;
            return bytes;
        }
    } else if (!strncmp(reply, "SWAPPED ", 8)) {
        if (sscanf(reply, "SWAPPED %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_WENT_TO_SWAP;
            return bytes;
        }
    } else if (!strncmp(reply, "LOGICAL ", 8)) {
        if (sscanf(reply, "LOGICAL %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_LOGICAL_ONLY;
            return bytes;
        }
    } else if (!strncmp(reply, "UNSUPPORTED", 11)) {
        if (outcome) *outcome = MR_COOP_REFUSED;
        return 0;
    }
    if (outcome) *outcome = MR_COOP_MALFORMED;
    return -1;
}

int64_t mr_coop_request_trim_scoped(const char *socket_path,
                                    const char *scope_name,
                                    int timeout_ms,
                                    enum mr_coop_outcome *outcome)
{
    if (outcome) *outcome = MR_COOP_UNREACHABLE;
    if (!mr_coop_scope_name_valid(scope_name)) {
        if (outcome) *outcome = MR_COOP_UNVERIFIED;
        return -1;
    }
    if (!socket_path)
        return mr_coop_request_trim_verified(scope_name, NULL,
                                             (uint64_t)geteuid(), "/proc",
                                             timeout_ms, outcome);
    const char *slash = strrchr(socket_path, '/');
    if (!slash) {
        if (outcome) *outcome = MR_COOP_UNVERIFIED;
        return -1;
    }
    char dir[PATH_MAX];
    size_t dlen = (size_t)(slash - socket_path);
    if (dlen == 0) {
        dir[0] = '/';
        dir[1] = '\0';
    } else {
        if (dlen >= sizeof(dir)) {
            if (outcome) *outcome = MR_COOP_UNVERIFIED;
            return -1;
        }
        memcpy(dir, socket_path, dlen);
        dir[dlen] = '\0';
    }
    char expected[MR_COOP_MAX_SCOPE_NAME + 8];
    int wrote = snprintf(expected, sizeof(expected), "%s.sock", scope_name);
    if (wrote < 0 || (size_t)wrote >= sizeof(expected) ||
        strcmp(slash + 1, expected) != 0) {
        if (outcome) *outcome = MR_COOP_UNVERIFIED;
        return -1;
    }
    return mr_coop_request_trim_verified(scope_name, dir, (uint64_t)geteuid(),
                                         "/proc", timeout_ms, outcome);
}

int64_t mr_coop_request_trim(const char *scope_name, const char *dir_override)
{
    enum mr_coop_outcome oc = MR_COOP_UNREACHABLE;
    int64_t r = mr_coop_request_trim_verified(scope_name, dir_override,
                                              (uint64_t)geteuid(), "/proc",
                                              2000, &oc);
    if (r < 0) return -1;
    if (oc == MR_COOP_RETURNED_PHYSICAL || oc == MR_COOP_LOGICAL_ONLY)
        return r;
    return -1;
}

/* --- GUI surface (R9.1 Task C, R9.2 verified identity) -------------------- */
int64_t mr_coop_gui_optin_count(void)
{
    struct mr_coop_summary sum;
    if (mr_coop_scan(NULL, (uint64_t)geteuid(), "/proc", &sum) != 0)
        return 0;
    return sum.authorized;
}

int64_t mr_coop_gui_rejected_count(void)
{
    struct mr_coop_summary sum;
    if (mr_coop_scan(NULL, (uint64_t)geteuid(), "/proc", &sum) != 0)
        return 0;
    return sum.unverified + sum.stale + sum.unsafe + sum.not_socket;
}

int mr_coop_any_app_listening(void)
{
    return mr_coop_any_app_authorized(NULL, (uint64_t)geteuid(), "/proc");
}
