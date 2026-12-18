/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R9 Agent B: cooperative release adapter — implementation. See app_coop.h.
 */
#define _POSIX_C_SOURCE 200809L
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "app_coop.h"

static void default_dir(char *buf, size_t n)
{
    const char *xdg = getenv(MR_COOP_DEFAULT_DIR_ENV);
    if (xdg && xdg[0])
        snprintf(buf, n, "%s/%s", xdg, MR_COOP_DIRNAME);
    else
        buf[0] = '\0';
}

int mr_coop_any_app_listening(void)
{
    char dir[PATH_MAX];
    default_dir(dir, sizeof(dir));
    if (!dir[0]) return 0;
    DIR *d = opendir(dir);
    if (!d) return 0;
    struct dirent *e;
    int found = 0;
    while ((e = readdir(d)) != NULL) {
        size_t len = strlen(e->d_name);
        if (len > 5 && !strcmp(e->d_name + len - 5, ".sock")) {
            found = 1;
            break;
        }
    }
    closedir(d);
    return found;
}

int64_t mr_coop_request_trim_scoped(const char *socket_path,
                                    const char *scope_name,
                                    int timeout_ms,
                                    enum mr_coop_outcome *outcome)
{
    char pathbuf[PATH_MAX];
    if (!socket_path) {
        if (!scope_name || !scope_name[0]) {
            if (outcome) *outcome = MR_COOP_UNREACHABLE;
            return -1;
        }
        char dir[PATH_MAX];
        default_dir(dir, sizeof(dir));
        if (!dir[0]) {
            if (outcome) *outcome = MR_COOP_UNREACHABLE;
            return -1;
        }
        snprintf(pathbuf, sizeof(pathbuf), "%s/%s.sock", dir, scope_name);
        socket_path = pathbuf;
    }
    if (outcome) *outcome = MR_COOP_UNREACHABLE;

    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(socket_path) >= sizeof(addr.sun_path)) {
        close(fd);
        return -1;
    }
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", socket_path);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1; /* no listener: the app did not opt in */
    }

    const char req[] = "TRIM\n";
    if (write(fd, req, sizeof(req) - 1) != (ssize_t)(sizeof(req) - 1)) {
        close(fd);
        return -1;
    }

    char reply[256];
    size_t used = 0;
    int elapsed = 0;
    while (used < sizeof(reply) - 1 && elapsed < timeout_ms) {
        struct pollfd p = { fd, POLLIN, 0 };
        int pr = poll(&p, 1, 50);
        if (pr < 0) { close(fd); return -1; }
        if (pr == 0) {
            elapsed += 50;
            continue;
        }
        ssize_t n = read(fd, reply + used, sizeof(reply) - 1 - used);
        if (n <= 0) break;
        used += (size_t)n;
        if (memchr(reply, '\n', used)) break;
    }
    close(fd);
    reply[used] = '\0';

    long long bytes = -1;
    if (strstr(reply, "TRIMMED ")) {
        if (sscanf(reply, "TRIMMED %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_RETURNED_PHYSICAL;
            return bytes;
        }
    } else if (strstr(reply, "SWAPPED ")) {
        if (sscanf(reply, "SWAPPED %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_WENT_TO_SWAP;
            return bytes; /* caller must NOT count this as physical */
        }
    } else if (strstr(reply, "LOGICAL ")) {
        if (sscanf(reply, "LOGICAL %lld", &bytes) == 1 && bytes >= 0) {
            if (outcome) *outcome = MR_COOP_LOGICAL_ONLY;
            return bytes;
        }
    } else if (strstr(reply, "UNSUPPORTED")) {
        if (outcome) *outcome = MR_COOP_REFUSED;
        return 0;
    }
    if (outcome) *outcome = MR_COOP_MALFORMED;
    return -1;
}

int64_t mr_coop_request_trim(const char *scope_name, const char *dir_override)
{
    char pathbuf[PATH_MAX];
    char dir[PATH_MAX];
    const char *dirp = dir_override;
    if (!dirp) {
        default_dir(dir, sizeof(dir));
        dirp = dir;
    }
    if (!scope_name || !scope_name[0] || !dirp[0]) return -1;
    snprintf(pathbuf, sizeof(pathbuf), "%s/%s.sock", dirp, scope_name);
    enum mr_coop_outcome oc;
    int64_t r = mr_coop_request_trim_scoped(pathbuf, NULL, 2000, &oc);
    if (r < 0) return -1;
    if (oc == MR_COOP_REFUSED || oc == MR_COOP_UNREACHABLE) return -1;
    if (oc == MR_COOP_WENT_TO_SWAP) return -1; /* not physical: scheduler
                                                  must not count it */
    return r;
}

/* --- GUI surface (R9.1 Task C) ------------------------------------------- */
/* A one-line honest status of the cooperative channel for the smart panel:
 * how many applications have opted in (by listening on their own socket).
 * No discovery beyond the socket directory, no probing of apps. */
int64_t mr_coop_gui_optin_count(void)
{
    char dir[PATH_MAX];
    default_dir(dir, sizeof(dir));
    if (!dir[0]) return 0;
    DIR *d = opendir(dir);
    if (!d) return 0;
    struct dirent *e;
    int64_t n = 0;
    while ((e = readdir(d)) != NULL) {
        size_t len = strlen(e->d_name);
        if (len > 5 && !strcmp(e->d_name + len - 5, ".sock")) n++;
    }
    closedir(d);
    return n;
}
