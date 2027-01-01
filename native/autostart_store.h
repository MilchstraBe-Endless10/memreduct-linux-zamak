/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef MEMREDUCT_AUTOSTART_STORE_H
#define MEMREDUCT_AUTOSTART_STORE_H

#include <stdint.h>

/* User-level XDG autostart only. No root, no system-wide path, no shell. */
enum mr_autostart_status {
    MR_AUTOSTART_OK = 0,
    MR_AUTOSTART_INVALID_ARGUMENT = 1,
    MR_AUTOSTART_BLOCKED_PATH = 2,
    MR_AUTOSTART_UNSAFE_OBJECT = 3,
    MR_AUTOSTART_IO_ERROR = 4
};

/* 1 when our user-level autostart entry exists as a regular file owned by
   this user and is not group/world-writable; 0 when absent; a negative
   MR_AUTOSTART_* status when the path or object is unsafe/unreadable. */
int64_t mr_autostart_enabled(void);

/* Enable or disable exactly:
     $XDG_CONFIG_HOME/autostart/memreduct-zamak.desktop
   or, when XDG_CONFIG_HOME is unset/relative:
     $HOME/.config/autostart/memreduct-zamak.desktop
   The entry launches /proc/self/exe with no arguments. Existing symlinks or
   foreign-owned objects at the directory/entry path are refused and never
   followed, overwritten, chmodded or removed. Returns MR_AUTOSTART_OK on
   success, otherwise one of MR_AUTOSTART_* and changes nothing outside its
   own temporary file. */
int64_t mr_autostart_set_enabled(int64_t enabled);

#endif
