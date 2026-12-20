/* SPDX-License-Identifier: GPL-3.0-or-later */
/* CI wrapper for shared GTK lifecycle code, including main-window close routing. */
/* R10-C note: the wrapper's own text is the zam object-cache key; when
 * gui_window.c gains new exported symbols, change a line here so the CI
 * object rebuilds (a bare touch of this file does not). */
#include "gui_window.c"
