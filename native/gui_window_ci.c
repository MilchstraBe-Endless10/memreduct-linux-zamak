/* SPDX-License-Identifier: GPL-3.0-or-later */
/* CI wrapper for shared GTK lifecycle code, including main-window close routing. */
/* The wrapper's own text is not the cache key for gui_window.c: the unified
 * build gate (scripts/zam-build.sh) fingerprints the transitive #include
 * closure and invalidates this object whenever gui_window.c changes. No
 * manual edit of this file is needed for an included-source change. */
#include "gui_window.c"
