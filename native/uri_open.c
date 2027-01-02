/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Small, testable bridge for the Help > Website action. Only explicit
 * https:// URLs are accepted; GIO's default URI handler is used directly,
 * so no shell or command string is ever constructed. */
#include "uri_open.h"

#include <stddef.h>
#include <string.h>

typedef struct _GError GError;
extern int g_app_info_launch_default_for_uri(const char *uri, void *context,
                                             GError **error);
extern void g_error_free(GError *error);

#define MR_URI_MAX_LENGTH 512

static int mr_uri_is_allowed(const char *uri)
{
    if (uri == NULL) {
        return 0;
    }
    size_t length = strlen(uri);
    if (length == 0 || length > MR_URI_MAX_LENGTH) {
        return 0;
    }
    static const char prefix[] = "https://";
    if (length <= sizeof(prefix) - 1 ||
        strncmp(uri, prefix, sizeof(prefix) - 1) != 0) {
        return 0;
    }
    for (size_t i = 0; i < length; i++) {
        unsigned char c = (unsigned char)uri[i];
        if (c <= 0x20 || c == 0x7f) {
            return 0;
        }
    }
    return 1;
}

int64_t mr_uri_open(const char *uri)
{
    if (!mr_uri_is_allowed(uri)) {
        return 0;
    }
    GError *error = NULL;
    int launched = g_app_info_launch_default_for_uri(uri, NULL, &error) != 0;
    if (error != NULL) {
        g_error_free(error);
    }
    return launched ? 1 : 0;
}
