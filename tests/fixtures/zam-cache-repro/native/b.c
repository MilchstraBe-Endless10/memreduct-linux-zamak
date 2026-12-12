/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Stage-1 initial b.c: f() returns 1, g() returns 2. The repro mutates only
 * this file (f returns 2; later g is renamed h) without touching a.c. */
#include <stdint.h>

int64_t f(void) { return 1; }
int64_t g(void) { return 2; }
