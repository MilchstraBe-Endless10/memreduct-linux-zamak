/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Stage-1 file: a.c is listed in zam.toml [native] sources and pulls in b.c
 * through #include, mirroring native/gui_window_ci.c -> native/gui_window.c. */
#include <stdint.h>
#include <unistd.h>
#include "b.c"

int64_t mr_repro_f(void) { return f(); }

/* Emits one ASCII digit (v mod 10) to stderr, unbuffered, so the test can read
 * which b.c behaviour was actually linked in. */
int64_t mr_repro_emit(int64_t v) {
    char c = (char)('0' + (int)(v % 10));
    (void)!write(2, &c, 1);
    (void)!write(2, "\n", 1);
    return 0;
}
