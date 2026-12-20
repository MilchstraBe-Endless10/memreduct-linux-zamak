/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Compile shared GTK lifecycle code, including close routing, without test hooks. */
/* R10-C note: the wrapper's own text is the zam object-cache key; when
 * gui_window.c gains new exported symbols, change a line here so the
 * production object rebuilds (a bare touch of this file does not). */
#define MR_GUI_PRODUCTION 1
#include "gui_window.c"
