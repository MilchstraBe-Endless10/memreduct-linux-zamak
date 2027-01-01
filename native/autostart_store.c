/* SPDX-License-Identifier: GPL-3.0-or-later */
#define _GNU_SOURCE
#include "autostart_store.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/openat2.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define AUTOSTART_DIR "autostart"
#define AUTOSTART_FILE "memreduct-zamak.desktop"
#define AUTOSTART_PATH_LIMIT 4096
#define AUTOSTART_CONTENT_LIMIT 8192

static int path_is_lexically_safe(const char *path) {
    if (path == NULL || path[0] != '/') return 0;
    const char *cursor = path + 1;
    while (*cursor != '\0') {
        while (*cursor == '/') cursor++;
        if (*cursor == '\0') break;
        const char *start = cursor;
        while (*cursor != '\0' && *cursor != '/') cursor++;
        size_t length = (size_t)(cursor - start);
        if ((length == 1 && start[0] == '.') ||
            (length == 2 && start[0] == '.' && start[1] == '.'))
            return 0;
    }
    return 1;
}

static int resolve_config_root(char *buffer, size_t capacity) {
#ifdef MR_AUTOSTART_TEST_ROOT
    const char *root = MR_AUTOSTART_TEST_ROOT;
    if (!path_is_lexically_safe(root)) return -1;
    int count = snprintf(buffer, capacity, "%s", root);
    return count > 0 && (size_t)count < capacity ? 0 : -1;
#else
    const char *xdg = getenv("XDG_CONFIG_HOME");
    if (xdg != NULL && xdg[0] != '\0' && xdg[0] == '/') {
        if (!path_is_lexically_safe(xdg)) return -1;
        int count = snprintf(buffer, capacity, "%s", xdg);
        return count > 0 && (size_t)count < capacity ? 0 : -1;
    }

    const char *home = getenv("HOME");
    if (home == NULL || home[0] == '\0' || !path_is_lexically_safe(home)) return -1;
    int count = snprintf(buffer, capacity, "%s/.config", home);
    return count > 0 && (size_t)count < capacity ? 0 : -1;
#endif
}

/* Use openat2 where present. Only ENOSYS permits the fixed-basename openat fallback. */
static int safe_openat(int directory_fd, const char *name, int flags, mode_t mode) {
#ifdef SYS_openat2
    struct open_how how;
    memset(&how, 0, sizeof(how));
    how.flags = (uint64_t)flags;
    how.mode = (flags & (O_CREAT | O_TMPFILE)) != 0 ? (uint64_t)mode : 0;
    how.resolve = RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_SYMLINKS;
    int fd = (int)syscall(SYS_openat2, directory_fd, name, &how, sizeof(how));
    if (fd >= 0 || errno != ENOSYS) return fd;
#else
    errno = ENOSYS;
#endif
    return openat(directory_fd, name, flags | O_CLOEXEC | O_NOFOLLOW, mode);
}

static int open_config_root(int *root_fd) {
    char path[AUTOSTART_PATH_LIMIT];
    if (resolve_config_root(path, sizeof(path)) == -1)
        return MR_AUTOSTART_BLOCKED_PATH;

    int fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (fd == -1) {
        if (errno == ELOOP) return MR_AUTOSTART_UNSAFE_OBJECT;
        struct stat link_info;
        if (fstatat(AT_FDCWD, path, &link_info, AT_SYMLINK_NOFOLLOW) == 0 &&
            S_ISLNK(link_info.st_mode))
            return MR_AUTOSTART_UNSAFE_OBJECT;
        return MR_AUTOSTART_BLOCKED_PATH;
    }

    struct stat info;
    if (fstat(fd, &info) == -1) {
        (void)close(fd);
        return MR_AUTOSTART_BLOCKED_PATH;
    }
    if (!S_ISDIR(info.st_mode)) {
        (void)close(fd);
        return MR_AUTOSTART_UNSAFE_OBJECT;
    }
    if (info.st_uid != geteuid() || (info.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        (void)close(fd);
        return MR_AUTOSTART_UNSAFE_OBJECT;
    }
    *root_fd = fd;
    return MR_AUTOSTART_OK;
}

/* Returns MR_AUTOSTART_OK with *dir_fd == -1 when the directory is absent and
   create == 0. Existing directories must be owned by us and not group/world
   writable; symlinks are refused through openat2/resolve and O_NOFOLLOW. */
static int open_autostart_dir(int root_fd, int create, int *dir_fd) {
    *dir_fd = -1;
    for (int attempt = 0; attempt < 4; attempt++) {
        struct stat before;
        if (fstatat(root_fd, AUTOSTART_DIR, &before, AT_SYMLINK_NOFOLLOW) == 0) {
            if (!S_ISDIR(before.st_mode) || before.st_uid != geteuid() ||
                (before.st_mode & (S_IWGRP | S_IWOTH)) != 0)
                return MR_AUTOSTART_UNSAFE_OBJECT;
            int fd = safe_openat(root_fd, AUTOSTART_DIR,
                                 O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW, 0);
            if (fd == -1) {
                if (errno == ENOENT) continue;
                return errno == ELOOP ? MR_AUTOSTART_UNSAFE_OBJECT : MR_AUTOSTART_BLOCKED_PATH;
            }
            struct stat after;
            if (fstat(fd, &after) == -1 || before.st_dev != after.st_dev ||
                before.st_ino != after.st_ino) {
                (void)close(fd);
                return MR_AUTOSTART_UNSAFE_OBJECT;
            }
            *dir_fd = fd;
            return MR_AUTOSTART_OK;
        }
        if (errno != ENOENT) return MR_AUTOSTART_BLOCKED_PATH;
        if (!create) return MR_AUTOSTART_OK;
        if (mkdirat(root_fd, AUTOSTART_DIR, 0700) == -1) {
            if (errno == EEXIST) continue;
            return MR_AUTOSTART_IO_ERROR;
        }
    }
    return MR_AUTOSTART_BLOCKED_PATH;
}

/* 1 present, 0 absent, negative MR_AUTOSTART_* unsafe/unreadable. */
static int inspect_entry(int dir_fd, struct stat *out) {
    struct stat info;
    if (fstatat(dir_fd, AUTOSTART_FILE, &info, AT_SYMLINK_NOFOLLOW) == -1) {
        if (errno == ENOENT) return 0;
        return -MR_AUTOSTART_IO_ERROR;
    }
    if (!S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & (S_IWGRP | S_IWOTH)) != 0)
        return -MR_AUTOSTART_UNSAFE_OBJECT;
    if (out != NULL) *out = info;
    return 1;
}

static int fsync_directory(int fd) {
    int result;
    do {
        result = fsync(fd);
    } while (result == -1 && errno == EINTR);
    return result;
}

int64_t mr_autostart_enabled(void) {
    int root_fd = -1;
    int status = open_config_root(&root_fd);
    if (status != MR_AUTOSTART_OK) return -status;

    int dir_fd = -1;
    status = open_autostart_dir(root_fd, 0, &dir_fd);
    (void)close(root_fd);
    if (status != MR_AUTOSTART_OK) return -status;
    if (dir_fd == -1) return 0;

    int present = inspect_entry(dir_fd, NULL);
    (void)close(dir_fd);
    return present;
}

static int read_self_executable(char *buffer, size_t capacity) {
    if (capacity < 2) return -1;
    ssize_t length = readlink("/proc/self/exe", buffer, capacity - 1);
    if (length <= 0 || (size_t)length >= capacity) return -1;
    buffer[length] = '\0';
    if (buffer[0] != '/' || !path_is_lexically_safe(buffer)) return -1;
    for (ssize_t i = 0; i < length; i++) {
        unsigned char c = (unsigned char)buffer[i];
        if (c < 0x20 || c == 0x7f) return -1;
    }
    return 0;
}

/* Desktop Entry Exec quoting: wrap in double quotes and escape reserved
   characters; '%' becomes '%%' so the path is never a field code. */
static int append_exec_quoted(char *buffer, size_t capacity, size_t *used,
                              const char *executable) {
    const char *cursor = executable;
    if (*used + 1 >= capacity) return -1;
    buffer[(*used)++] = '"';
    for (; *cursor != '\0'; cursor++) {
        char c = *cursor;
        if (c == '"' || c == '\\' || c == '`' || c == '$') {
            if (*used + 2 >= capacity) return -1;
            buffer[(*used)++] = '\\';
            buffer[(*used)++] = c;
        } else if (c == '%') {
            if (*used + 2 >= capacity) return -1;
            buffer[(*used)++] = '%';
            buffer[(*used)++] = '%';
        } else {
            if (*used + 1 >= capacity) return -1;
            buffer[(*used)++] = c;
        }
    }
    if (*used + 2 >= capacity) return -1;
    buffer[(*used)++] = '"';
    buffer[*used] = '\0';
    return 0;
}

static int write_all(int fd, const char *bytes, size_t length) {
    size_t written = 0;
    while (written < length) {
        ssize_t result = write(fd, bytes + written, length - written);
        if (result == -1) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (result == 0) {
            errno = EIO;
            return -1;
        }
        written += (size_t)result;
    }
    return 0;
}

static int write_entry(int dir_fd) {
    char executable[AUTOSTART_PATH_LIMIT];
    if (read_self_executable(executable, sizeof(executable)) == -1)
        return MR_AUTOSTART_BLOCKED_PATH;

    char content[AUTOSTART_CONTENT_LIMIT];
    size_t used = 0;
    int prefix = snprintf(content, sizeof(content),
                          "[Desktop Entry]\n"
                          "Type=Application\n"
                          "Version=1.0\n"
                          "Name=Mem Reduct\n"
                          "Comment=Memory cache manager\n"
                          "Exec=");
    if (prefix <= 0 || (size_t)prefix >= sizeof(content)) return MR_AUTOSTART_IO_ERROR;
    used = (size_t)prefix;
    if (append_exec_quoted(content, sizeof(content), &used, executable) == -1)
        return MR_AUTOSTART_IO_ERROR;
    int suffix = snprintf(content + used, sizeof(content) - used,
                          "\n"
                          "Icon=utilities-system-monitor\n"
                          "Terminal=false\n"
                          "Categories=System;Monitor;\n"
                          "StartupNotify=false\n"
                          "X-GNOME-Autostart-enabled=true\n");
    if (suffix <= 0 || (size_t)suffix >= sizeof(content) - used)
        return MR_AUTOSTART_IO_ERROR;
    used += (size_t)suffix;

    char temporary[128];
    int temp_fd = -1;
    for (int attempt = 0; attempt < 64; attempt++) {
        int count = snprintf(temporary, sizeof(temporary),
                             ".memreduct-zamak.desktop.tmp.%ld.%d",
                             (long)getpid(), attempt);
        if (count <= 0 || (size_t)count >= sizeof(temporary))
            return MR_AUTOSTART_IO_ERROR;
        temp_fd = safe_openat(dir_fd, temporary,
                              O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0644);
        if (temp_fd >= 0) break;
        if (errno != EEXIST) return MR_AUTOSTART_IO_ERROR;
    }
    if (temp_fd == -1) return MR_AUTOSTART_IO_ERROR;

    int result = MR_AUTOSTART_OK;
    if (write_all(temp_fd, content, used) == -1) result = MR_AUTOSTART_IO_ERROR;
    if (result == MR_AUTOSTART_OK) {
        int sync_result;
        do {
            sync_result = fsync(temp_fd);
        } while (sync_result == -1 && errno == EINTR);
        if (sync_result == -1) result = MR_AUTOSTART_IO_ERROR;
    }
    if (close(temp_fd) == -1 && result == MR_AUTOSTART_OK)
        result = MR_AUTOSTART_IO_ERROR;
    if (result == MR_AUTOSTART_OK &&
        renameat(dir_fd, temporary, dir_fd, AUTOSTART_FILE) == -1)
        result = MR_AUTOSTART_IO_ERROR;
    if (result != MR_AUTOSTART_OK) {
        (void)unlinkat(dir_fd, temporary, 0);
        return result;
    }
    if (fsync_directory(dir_fd) == -1) return MR_AUTOSTART_IO_ERROR;
    return MR_AUTOSTART_OK;
}

int64_t mr_autostart_set_enabled(int64_t enabled) {
    if (enabled != 0 && enabled != 1) return MR_AUTOSTART_INVALID_ARGUMENT;

    int root_fd = -1;
    int status = open_config_root(&root_fd);
    if (status != MR_AUTOSTART_OK) return status;

    int dir_fd = -1;
    status = open_autostart_dir(root_fd, enabled == 1 ? 1 : 0, &dir_fd);
    (void)close(root_fd);
    if (status != MR_AUTOSTART_OK) return status;

    if (enabled == 0) {
        if (dir_fd == -1) return MR_AUTOSTART_OK;
        int present = inspect_entry(dir_fd, NULL);
        if (present < 0) {
            (void)close(dir_fd);
            return -present;
        }
        if (present == 0) {
            (void)close(dir_fd);
            return MR_AUTOSTART_OK;
        }
        if (unlinkat(dir_fd, AUTOSTART_FILE, 0) == -1) {
            (void)close(dir_fd);
            return MR_AUTOSTART_IO_ERROR;
        }
        if (fsync_directory(dir_fd) == -1) {
            (void)close(dir_fd);
            return MR_AUTOSTART_IO_ERROR;
        }
        (void)close(dir_fd);
        return MR_AUTOSTART_OK;
    }

    int present = inspect_entry(dir_fd, NULL);
    if (present < 0) {
        (void)close(dir_fd);
        return -present;
    }
    status = write_entry(dir_fd);
    (void)close(dir_fd);
    return status;
}
