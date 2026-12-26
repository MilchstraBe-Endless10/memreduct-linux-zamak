/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Compile shared GTK lifecycle code, including close routing, without test hooks. */
/* The wrapper's own text is not the cache key for gui_window.c: the unified
 * build gate (scripts/zam-build.sh) fingerprints the transitive #include
 * closure and invalidates this object whenever gui_window.c changes. No
 * manual edit of this file is needed for an included-source change. */
#define MR_GUI_PRODUCTION 1
#include "gui_window.c"
