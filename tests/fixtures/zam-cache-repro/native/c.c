/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Stage-2 file: a separate translation unit that references a function
 * DEFINED in b.c (compiled into a.c's object via #include). The link-error
 * stage renames g -> h in b.c and updates this file, leaving a.c untouched. */
#include <stdint.h>

int64_t g(void);

int64_t mr_repro_c(void) { return g(); }
