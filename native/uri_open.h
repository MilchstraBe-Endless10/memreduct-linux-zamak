/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef MR_URI_OPEN_H
#define MR_URI_OPEN_H

#include <stdint.h>

/* Opens an explicit https URL through the desktop's default URI handler.
 * Returns 1 when the handler accepted the request, 0 for an invalid or
 * unsafe URI or when no handler could launch it. No shell is involved. */
int64_t mr_uri_open(const char *uri);

#endif /* MR_URI_OPEN_H */
