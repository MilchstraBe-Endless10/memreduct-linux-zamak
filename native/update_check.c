/* SPDX-License-Identifier: GPL-3.0-or-later */
#define _POSIX_C_SOURCE 200809L

#include "update_check.h"

#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

/* Structural GIO declarations, same header-free ABI idiom as tray_bridge.c:
 * the Zamak build links GTK3/GIO but does not add pkg-config include
 * directories for every native unit, so no gio/gio.h here. */
typedef struct _GSocketClient GSocketClient;
typedef struct _GSocketConnection GSocketConnection;
typedef struct _GIOStream GIOStream;
typedef struct _GInputStream GInputStream;
typedef struct _GOutputStream GOutputStream;
typedef struct _GSocket GSocket;
typedef struct _GError GError;

extern GSocketClient *g_socket_client_new(void);
extern void g_socket_client_set_tls(GSocketClient *client, int tls);
extern void g_socket_client_set_timeout(GSocketClient *client, unsigned int timeout);
extern GSocketConnection *g_socket_client_connect_to_host(
    GSocketClient *client, const char *host, unsigned short port,
    void *cancellable, GError **error);
extern GSocket *g_socket_connection_get_socket(GSocketConnection *connection);
extern void g_socket_set_timeout(GSocket *socket, unsigned int timeout);
extern GInputStream *g_io_stream_get_input_stream(GIOStream *stream);
extern GOutputStream *g_io_stream_get_output_stream(GIOStream *stream);
extern int g_output_stream_write_all(GOutputStream *stream, const void *buffer,
                                     size_t count, size_t *bytes_written,
                                     void *cancellable, GError **error);
extern int g_output_stream_flush(GOutputStream *stream, void *cancellable,
                                 GError **error);
extern ssize_t g_input_stream_read(GInputStream *stream, void *buffer,
                                   size_t count, void *cancellable,
                                   GError **error);
extern void g_object_unref(void *object);
extern void g_error_free(GError *error);

#define MR_UPDATE_HOST "github.com"
#define MR_UPDATE_PORT 443
#define MR_UPDATE_FEED_PATH \
    "/MilchstraBe-Endless10/memreduct-linux-zamak/releases.atom"
#define MR_UPDATE_RELEASE_PREFIX \
    "https://github.com/MilchstraBe-Endless10/memreduct-linux-zamak/releases/tag/"
#define MR_UPDATE_CONNECT_TIMEOUT_SECONDS 10U
#define MR_UPDATE_MAX_RAW_BYTES (1024U * 1024U)
#define MR_UPDATE_MAX_BODY_BYTES (512U * 1024U)
#define MR_UPDATE_MAX_HEADER_BYTES 32768U
#define MR_UPDATE_MAX_VERSION_LENGTH 64U
#define MR_UPDATE_MAX_TAG_LENGTH 64U
#define MR_UPDATE_MAX_URL_LENGTH 256U
#define MR_UPDATE_ERROR_CODE_UNSET -1

struct semver {
    unsigned long major;
    unsigned long minor;
    unsigned long patch;
    const char *pre;
    size_t pre_len;
};

struct update_state {
    int64_t status;
    int64_t error;
    int worker_active;
    char latest_tag[MR_UPDATE_MAX_TAG_LENGTH + 1U];
    char release_url[MR_UPDATE_MAX_URL_LENGTH + 1U];
};

static pthread_mutex_t state_lock = PTHREAD_MUTEX_INITIALIZER;
static struct update_state state = {
    MR_UPDATE_STATUS_IDLE, MR_UPDATE_ERROR_NONE, 0, "", ""
};

#ifdef MR_UPDATE_CHECK_TESTING
static int test_fetch_enabled;
static int64_t test_fetch_http_status;
static char *test_fetch_body;
static size_t test_fetch_body_length;
static char *test_fetch_raw;
static size_t test_fetch_raw_length;
#endif

static int ascii_is_digit(char c)
{
    return c >= '0' && c <= '9';
}

static int ascii_is_alnum(char c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
           (c >= 'A' && c <= 'Z');
}

static int ascii_is_identifier_char(char c)
{
    return ascii_is_alnum(c) || c == '-';
}

static int ascii_is_build_char(char c)
{
    return ascii_is_alnum(c) || c == '-' || c == '.';
}

static int parse_numeric_component(const char *text, size_t length,
                                   size_t *position, unsigned long *value)
{
    size_t start = *position;
    if (start >= length || !ascii_is_digit(text[start])) {
        return -1;
    }
    if (text[start] == '0' && start + 1U < length &&
        ascii_is_digit(text[start + 1U])) {
        return -1;
    }
    unsigned long parsed = 0;
    size_t cursor = start;
    while (cursor < length && ascii_is_digit(text[cursor])) {
        if (parsed > 999999999UL) {
            return -1;
        }
        parsed = parsed * 10UL + (unsigned long)(text[cursor] - '0');
        cursor++;
    }
    *position = cursor;
    *value = parsed;
    return 0;
}

static int validate_prerelease(const char *text, size_t start, size_t end)
{
    if (start >= end) {
        return -1;
    }
    size_t cursor = start;
    while (cursor < end) {
        size_t segment_start = cursor;
        while (cursor < end && text[cursor] != '.') {
            if (!ascii_is_identifier_char(text[cursor])) {
                return -1;
            }
            cursor++;
        }
        size_t segment_length = cursor - segment_start;
        if (segment_length == 0) {
            return -1;
        }
        int numeric = 1;
        for (size_t i = segment_start; i < cursor; i++) {
            if (!ascii_is_digit(text[i])) {
                numeric = 0;
                break;
            }
        }
        if (numeric && segment_length > 1U && text[segment_start] == '0') {
            return -1;
        }
        if (cursor < end) {
            cursor++;
            if (cursor == end) {
                return -1;
            }
        }
    }
    return 0;
}

static int validate_build(const char *text, size_t start, size_t end)
{
    if (start >= end) {
        return -1;
    }
    size_t cursor = start;
    while (cursor < end) {
        if (text[cursor] == '.' &&
            (cursor == start || cursor + 1U == end || text[cursor - 1U] == '.')) {
            return -1;
        }
        if (!ascii_is_build_char(text[cursor])) {
            return -1;
        }
        cursor++;
    }
    return 0;
}

static int parse_semver(const char *text, struct semver *out)
{
    if (text == NULL || out == NULL) {
        return -1;
    }
    size_t length = strlen(text);
    if (length == 0 || length > MR_UPDATE_MAX_VERSION_LENGTH) {
        return -1;
    }
    size_t position = 0;
    if (text[position] == 'v' || text[position] == 'V') {
        position++;
    }
    memset(out, 0, sizeof(*out));
    if (parse_numeric_component(text, length, &position, &out->major) != 0) {
        return -1;
    }
    if (position >= length || text[position] != '.') {
        return -1;
    }
    position++;
    if (parse_numeric_component(text, length, &position, &out->minor) != 0) {
        return -1;
    }
    if (position >= length || text[position] != '.') {
        return -1;
    }
    position++;
    if (parse_numeric_component(text, length, &position, &out->patch) != 0) {
        return -1;
    }
    if (position == length) {
        return 0;
    }
    if (text[position] == '-') {
        position++;
        size_t pre_start = position;
        while (position < length && text[position] != '+') {
            position++;
        }
        size_t pre_end = position;
        if (validate_prerelease(text, pre_start, pre_end) != 0) {
            return -1;
        }
        out->pre = text + pre_start;
        out->pre_len = pre_end - pre_start;
    } else if (text[position] != '+') {
        return -1;
    }
    if (position < length) {
        if (text[position] != '+') {
            return -1;
        }
        position++;
        if (validate_build(text, position, length) != 0) {
            return -1;
        }
    }
    return 0;
}

static int compare_prerelease(const char *left, size_t left_len,
                              const char *right, size_t right_len)
{
    if (left_len == 0 && right_len == 0) {
        return 0;
    }
    if (left_len == 0) {
        return 1;
    }
    if (right_len == 0) {
        return -1;
    }
    size_t left_pos = 0;
    size_t right_pos = 0;
    while (left_pos < left_len && right_pos < right_len) {
        size_t left_start = left_pos;
        while (left_pos < left_len && left[left_pos] != '.') {
            left_pos++;
        }
        size_t left_segment = left_pos - left_start;
        size_t right_start = right_pos;
        while (right_pos < right_len && right[right_pos] != '.') {
            right_pos++;
        }
        size_t right_segment = right_pos - right_start;
        int left_numeric = 1;
        for (size_t i = 0; i < left_segment; i++) {
            if (!ascii_is_digit(left[left_start + i])) {
                left_numeric = 0;
                break;
            }
        }
        int right_numeric = 1;
        for (size_t i = 0; i < right_segment; i++) {
            if (!ascii_is_digit(right[right_start + i])) {
                right_numeric = 0;
                break;
            }
        }
        int comparison;
        if (left_numeric && right_numeric) {
            if (left_segment < right_segment) {
                comparison = -1;
            } else if (left_segment > right_segment) {
                comparison = 1;
            } else {
                comparison = memcmp(left + left_start, right + right_start,
                                    left_segment);
            }
        } else if (left_numeric) {
            comparison = -1;
        } else if (right_numeric) {
            comparison = 1;
        } else {
            size_t common = left_segment < right_segment
                                ? left_segment
                                : right_segment;
            comparison = memcmp(left + left_start, right + right_start, common);
            if (comparison == 0) {
                if (left_segment < right_segment) {
                    comparison = -1;
                } else if (left_segment > right_segment) {
                    comparison = 1;
                }
            }
        }
        if (comparison != 0) {
            return comparison < 0 ? -1 : 1;
        }
        if (left_pos < left_len) {
            left_pos++;
        }
        if (right_pos < right_len) {
            right_pos++;
        }
    }
    if (left_pos < left_len) {
        return 1;
    }
    if (right_pos < right_len) {
        return -1;
    }
    return 0;
}

int64_t mr_update_check_compare_versions(const char *left, const char *right)
{
    struct semver left_version;
    struct semver right_version;
    if (parse_semver(left, &left_version) != 0 ||
        parse_semver(right, &right_version) != 0) {
        return -2;
    }
    if (left_version.major != right_version.major) {
        return left_version.major < right_version.major ? -1 : 1;
    }
    if (left_version.minor != right_version.minor) {
        return left_version.minor < right_version.minor ? -1 : 1;
    }
    if (left_version.patch != right_version.patch) {
        return left_version.patch < right_version.patch ? -1 : 1;
    }
    return compare_prerelease(left_version.pre, left_version.pre_len,
                              right_version.pre, right_version.pre_len);
}

static const char *find_bytes(const unsigned char *haystack, size_t haystack_len,
                              const char *needle)
{
    size_t needle_len = strlen(needle);
    if (needle_len == 0 || needle_len > haystack_len) {
        return NULL;
    }
    for (size_t i = 0; i + needle_len <= haystack_len; i++) {
        if (memcmp(haystack + i, needle, needle_len) == 0) {
            return (const char *)(haystack + i);
        }
    }
    return NULL;
}

static int ascii_case_equal(const char *left, size_t left_len, const char *right)
{
    size_t right_len = strlen(right);
    if (left_len != right_len) {
        return 0;
    }
    for (size_t i = 0; i < left_len; i++) {
        char a = left[i];
        char b = right[i];
        if (a >= 'A' && a <= 'Z') {
            a = (char)(a - 'A' + 'a');
        }
        if (b >= 'A' && b <= 'Z') {
            b = (char)(b - 'A' + 'a');
        }
        if (a != b) {
            return 0;
        }
    }
    return 1;
}

static int contains_case_insensitive(const char *text, size_t length,
                                     const char *needle)
{
    size_t needle_len = strlen(needle);
    if (needle_len == 0 || needle_len > length) {
        return 0;
    }
    for (size_t i = 0; i + needle_len <= length; i++) {
        if (ascii_case_equal(text + i, needle_len, needle)) {
            return 1;
        }
    }
    return 0;
}

static int parse_chunk_size(const unsigned char *data, size_t length,
                            size_t *position, size_t *chunk_size)
{
    size_t cursor = *position;
    size_t value = 0;
    size_t digits = 0;
    while (cursor < length) {
        unsigned char c = data[cursor];
        int digit = -1;
        if (c >= '0' && c <= '9') {
            digit = (int)(c - '0');
        } else if (c >= 'a' && c <= 'f') {
            digit = 10 + (int)(c - 'a');
        } else if (c >= 'A' && c <= 'F') {
            digit = 10 + (int)(c - 'A');
        }
        if (digit < 0) {
            break;
        }
        if (value > (((size_t)-1) >> 4)) {
            return -1;
        }
        value = (value << 4) | (size_t)digit;
        digits++;
        cursor++;
    }
    if (digits == 0) {
        return -1;
    }
    if (value > MR_UPDATE_MAX_BODY_BYTES) {
        return -2;
    }
    while (cursor < length && (data[cursor] == ' ' || data[cursor] == '\t')) {
        cursor++;
    }
    if (cursor < length && data[cursor] == ';') {
        while (cursor < length && data[cursor] != '\n') {
            cursor++;
        }
    }
    if (cursor >= length) {
        return -1;
    }
    if (data[cursor] == '\r') {
        cursor++;
        if (cursor >= length || data[cursor] != '\n') {
            return -1;
        }
        cursor++;
    } else if (data[cursor] == '\n') {
        cursor++;
    } else {
        return -1;
    }
    *position = cursor;
    *chunk_size = value;
    return 0;
}

static int decode_chunked_body(const unsigned char *data, size_t length,
                               char **body_out, size_t *body_length_out,
                               int64_t *error_out)
{
    unsigned char *decoded = malloc(MR_UPDATE_MAX_BODY_BYTES + 1U);
    if (decoded == NULL) {
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    size_t position = 0;
    size_t out_length = 0;
    while (position < length) {
        size_t chunk_size = 0;
        int chunk_result =
            parse_chunk_size(data, length, &position, &chunk_size);
        if (chunk_result != 0) {
            free(decoded);
            *error_out = chunk_result == -2 ? MR_UPDATE_ERROR_TOO_LARGE
                                            : MR_UPDATE_ERROR_RESPONSE;
            return -1;
        }
        if (chunk_size == 0) {
            break;
        }
        if (chunk_size > MR_UPDATE_MAX_BODY_BYTES - out_length) {
            free(decoded);
            *error_out = MR_UPDATE_ERROR_TOO_LARGE;
            return -1;
        }
        if (position + chunk_size > length) {
            free(decoded);
            *error_out = MR_UPDATE_ERROR_RESPONSE;
            return -1;
        }
        memcpy(decoded + out_length, data + position, chunk_size);
        out_length += chunk_size;
        position += chunk_size;
        if (position < length && data[position] == '\r') {
            position++;
        }
        if (position >= length || data[position] != '\n') {
            free(decoded);
            *error_out = MR_UPDATE_ERROR_RESPONSE;
            return -1;
        }
        position++;
    }
    decoded[out_length] = '\0';
    *body_out = (char *)decoded;
    *body_length_out = out_length;
    *error_out = MR_UPDATE_ERROR_NONE;
    return 0;
}

static int parse_http_response(const unsigned char *raw, size_t raw_length,
                               char **body_out, size_t *body_length_out,
                               int64_t *error_out)
{
    const char *header_end = find_bytes(raw, raw_length, "\r\n\r\n");
    size_t separator_length = 4U;
    if (header_end == NULL) {
        header_end = find_bytes(raw, raw_length, "\n\n");
        separator_length = 2U;
    }
    if (header_end == NULL) {
        *error_out = MR_UPDATE_ERROR_RESPONSE;
        return -1;
    }
    size_t header_length = (size_t)(header_end - (const char *)raw);
    if (header_length > MR_UPDATE_MAX_HEADER_BYTES) {
        *error_out = MR_UPDATE_ERROR_TOO_LARGE;
        return -1;
    }
    if (header_length < 12U || memcmp(raw, "HTTP/1.", 7U) != 0 ||
        (raw[7] != '0' && raw[7] != '1')) {
        *error_out = MR_UPDATE_ERROR_RESPONSE;
        return -1;
    }
    size_t status_pos = 8U;
    if (status_pos >= header_length || raw[status_pos] != ' ') {
        *error_out = MR_UPDATE_ERROR_RESPONSE;
        return -1;
    }
    status_pos++;
    if (status_pos + 3U > header_length ||
        !ascii_is_digit((char)raw[status_pos]) ||
        !ascii_is_digit((char)raw[status_pos + 1U]) ||
        !ascii_is_digit((char)raw[status_pos + 2U])) {
        *error_out = MR_UPDATE_ERROR_RESPONSE;
        return -1;
    }
    int status_code = (raw[status_pos] - '0') * 100 +
                      (raw[status_pos + 1U] - '0') * 10 +
                      (raw[status_pos + 2U] - '0');
    if (status_code != 200) {
        *error_out = MR_UPDATE_ERROR_HTTP;
        return -1;
    }

    int chunked = 0;
    int have_content_length = 0;
    size_t content_length = 0;
    const char *line = (const char *)raw + 7U;
    const char *header_limit = (const char *)raw + header_length;
    while (line < header_limit) {
        const char *line_end = line;
        while (line_end < header_limit && *line_end != '\n') {
            line_end++;
        }
        size_t line_length = (size_t)(line_end - line);
        if (line_length > 0 && line[line_length - 1U] == '\r') {
            line_length--;
        }
        const char *colon = memchr(line, ':', line_length);
        if (colon != NULL) {
            size_t name_length = (size_t)(colon - line);
            const char *value = colon + 1;
            size_t value_length = line_length - name_length - 1U;
            while (value_length > 0 &&
                   (*value == ' ' || *value == '\t')) {
                value++;
                value_length--;
            }
            while (value_length > 0 &&
                   (value[value_length - 1U] == ' ' ||
                    value[value_length - 1U] == '\t')) {
                value_length--;
            }
            if (ascii_case_equal(line, name_length, "transfer-encoding") &&
                contains_case_insensitive(value, value_length, "chunked")) {
                chunked = 1;
            } else if (ascii_case_equal(line, name_length, "content-length")) {
                if (value_length == 0 || value_length > 9U) {
                    *error_out = MR_UPDATE_ERROR_RESPONSE;
                    return -1;
                }
                size_t parsed = 0;
                for (size_t i = 0; i < value_length; i++) {
                    if (!ascii_is_digit(value[i])) {
                        *error_out = MR_UPDATE_ERROR_RESPONSE;
                        return -1;
                    }
                    parsed = parsed * 10U + (size_t)(value[i] - '0');
                }
                have_content_length = 1;
                content_length = parsed;
            }
        }
        line = line_end + 1;
    }

    const unsigned char *body_start =
        (const unsigned char *)header_end + separator_length;
    size_t body_length = raw_length - (size_t)(body_start - raw);
    if (chunked) {
        return decode_chunked_body(body_start, body_length, body_out,
                                   body_length_out, error_out);
    }
    if (have_content_length) {
        if (body_length < content_length) {
            *error_out = MR_UPDATE_ERROR_RESPONSE;
            return -1;
        }
        body_length = content_length;
    }
    if (body_length > MR_UPDATE_MAX_BODY_BYTES) {
        *error_out = MR_UPDATE_ERROR_TOO_LARGE;
        return -1;
    }
    char *body = malloc(body_length + 1U);
    if (body == NULL) {
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    memcpy(body, body_start, body_length);
    body[body_length] = '\0';
    *body_out = body;
    *body_length_out = body_length;
    *error_out = MR_UPDATE_ERROR_NONE;
    return 0;
}

#ifdef MR_UPDATE_CHECK_TESTING
static int fetch_test_body(char **body_out, size_t *body_length_out,
                           int64_t *error_out)
{
    pthread_mutex_lock(&state_lock);
    int enabled = test_fetch_enabled;
    int64_t http_status = test_fetch_http_status;
    size_t length = test_fetch_body_length;
    size_t raw_length = test_fetch_raw_length;
    int raw_present = test_fetch_raw != NULL;
    char *copy = NULL;
    char *raw_copy = NULL;
    if (enabled) {
        if (raw_present) {
            raw_copy = malloc(raw_length + 1U);
            if (raw_copy != NULL) {
                memcpy(raw_copy, test_fetch_raw, raw_length);
                raw_copy[raw_length] = '\0';
            }
        } else {
            copy = malloc(length + 1U);
            if (copy != NULL) {
                memcpy(copy, test_fetch_body, length);
                copy[length] = '\0';
            }
        }
    }
    pthread_mutex_unlock(&state_lock);
    if (!enabled) {
        return 0;
    }
    if (raw_present) {
        if (raw_copy == NULL) {
            *error_out = MR_UPDATE_ERROR_NETWORK;
            return 1;
        }
        (void)parse_http_response((const unsigned char *)raw_copy,
                                  raw_length, body_out, body_length_out,
                                  error_out);
        free(raw_copy);
        return 1;
    }
    if (http_status == 0) {
        free(copy);
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return 1;
    }
    if (http_status != 200) {
        free(copy);
        *error_out = MR_UPDATE_ERROR_HTTP;
        return 1;
    }
    if (copy == NULL) {
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return 1;
    }
    *body_out = copy;
    *body_length_out = length;
    *error_out = MR_UPDATE_ERROR_NONE;
    return 1;
}
#endif

static int fetch_atom(char **body_out, size_t *body_length_out,
                      int64_t *error_out)
{
    *body_out = NULL;
    *body_length_out = 0;
    *error_out = MR_UPDATE_ERROR_NONE;
#ifdef MR_UPDATE_CHECK_TESTING
    if (fetch_test_body(body_out, body_length_out, error_out)) {
        return *error_out == MR_UPDATE_ERROR_NONE ? 0 : -1;
    }
#endif
    GSocketClient *client = g_socket_client_new();
    if (client == NULL) {
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    g_socket_client_set_tls(client, 1);
    g_socket_client_set_timeout(client, MR_UPDATE_CONNECT_TIMEOUT_SECONDS);
    GError *error = NULL;
    GSocketConnection *connection = g_socket_client_connect_to_host(
        client, MR_UPDATE_HOST, MR_UPDATE_PORT, NULL, &error);
    if (error != NULL) {
        g_error_free(error);
    }
    if (connection == NULL) {
        g_object_unref(client);
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    GSocket *socket = g_socket_connection_get_socket(connection);
    if (socket != NULL) {
        g_socket_set_timeout(socket, MR_UPDATE_CONNECT_TIMEOUT_SECONDS);
    }
    GInputStream *input = g_io_stream_get_input_stream((GIOStream *)connection);
    GOutputStream *output =
        g_io_stream_get_output_stream((GIOStream *)connection);
    static const char request[] =
        "GET " MR_UPDATE_FEED_PATH " HTTP/1.1\r\n"
        "Host: " MR_UPDATE_HOST "\r\n"
        "User-Agent: MemReduct-Zamak\r\n"
        "Accept: application/atom+xml\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n"
        "\r\n";
    size_t written = 0;
    int ok = input != NULL && output != NULL &&
             g_output_stream_write_all(output, request, sizeof(request) - 1U,
                                       &written, NULL, &error) != 0 &&
             written == sizeof(request) - 1U;
    if (ok) {
        ok = g_output_stream_flush(output, NULL, &error) != 0;
    }
    if (error != NULL) {
        g_error_free(error);
        error = NULL;
    }
    if (!ok) {
        g_object_unref(connection);
        g_object_unref(client);
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }

    unsigned char *raw = malloc(MR_UPDATE_MAX_RAW_BYTES + 1U);
    if (raw == NULL) {
        g_object_unref(connection);
        g_object_unref(client);
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    size_t total = 0;
    int read_failed = 0;
    int too_large = 0;
    while (total < MR_UPDATE_MAX_RAW_BYTES) {
        ssize_t count = g_input_stream_read(input, raw + total,
                                            MR_UPDATE_MAX_RAW_BYTES - total,
                                            NULL, &error);
        if (error != NULL) {
            g_error_free(error);
            error = NULL;
        }
        if (count < 0) {
            read_failed = 1;
            break;
        }
        if (count == 0) {
            break;
        }
        total += (size_t)count;
        if (total == MR_UPDATE_MAX_RAW_BYTES) {
            too_large = 1;
            break;
        }
    }
    g_object_unref(connection);
    g_object_unref(client);
    if (read_failed) {
        free(raw);
        *error_out = MR_UPDATE_ERROR_NETWORK;
        return -1;
    }
    if (too_large) {
        free(raw);
        *error_out = MR_UPDATE_ERROR_TOO_LARGE;
        return -1;
    }
    int parse_result = parse_http_response(raw, total, body_out, body_length_out,
                                           error_out);
    free(raw);
    return parse_result;
}

static int parse_atom_release(const char *body, size_t length,
                              char *tag_out, size_t tag_capacity,
                              char *url_out, size_t url_capacity)
{
    if (body == NULL || tag_out == NULL || url_out == NULL ||
        length == 0 || length > MR_UPDATE_MAX_BODY_BYTES ||
        tag_capacity == 0 || url_capacity == 0) {
        return -1;
    }
    if (memchr(body, '\0', length) != NULL) {
        return -1;
    }
    const char *entry = strstr(body, "<entry");
    if (entry == NULL) {
        return -1;
    }
    const char *entry_open_end = strchr(entry, '>');
    if (entry_open_end == NULL) {
        return -1;
    }
    const char *entry_end = strstr(entry_open_end + 1, "</entry>");
    if (entry_end == NULL) {
        return -1;
    }
    static const char prefix[] = MR_UPDATE_RELEASE_PREFIX;
    const size_t prefix_length = sizeof(prefix) - 1U;
    const char *cursor = entry_open_end + 1;
    while (cursor < entry_end) {
        const char *found = strstr(cursor, prefix);
        if (found == NULL || found >= entry_end) {
            break;
        }
        const char *quote = found - 1;
        if (quote < entry_open_end) {
            return -1;
        }
        char quote_char = *quote;
        if (quote_char != '"' && quote_char != '\'') {
            cursor = found + 1;
            continue;
        }
        const char *attribute = quote - 5;
        if (attribute <= entry_open_end ||
            memcmp(attribute, "href=", 5U) != 0) {
            cursor = found + 1;
            continue;
        }
        char before_attribute = attribute[-1];
        if (before_attribute != ' ' && before_attribute != '\t' &&
            before_attribute != '\n' && before_attribute != '\r') {
            cursor = found + 1;
            continue;
        }
        const char *tag_start = found + prefix_length;
        const char *tag_end = tag_start;
        while (tag_end < entry_end && *tag_end != quote_char) {
            unsigned char c = (unsigned char)*tag_end;
            if (!(ascii_is_alnum((char)c) || c == '.' || c == '_' ||
                  c == '+' || c == '-')) {
                return -1;
            }
            tag_end++;
        }
        if (tag_end >= entry_end || *tag_end != quote_char) {
            return -1;
        }
        size_t tag_length = (size_t)(tag_end - tag_start);
        if (tag_length == 0 || tag_length > MR_UPDATE_MAX_TAG_LENGTH ||
            tag_length + 1U > tag_capacity) {
            return -1;
        }
        if (prefix_length + tag_length + 1U > url_capacity) {
            return -1;
        }
        memcpy(tag_out, tag_start, tag_length);
        tag_out[tag_length] = '\0';
        memcpy(url_out, prefix, prefix_length);
        memcpy(url_out + prefix_length, tag_start, tag_length);
        url_out[prefix_length + tag_length] = '\0';
        return 0;
    }
    return -1;
}

static void *update_worker(void *argument)
{
    pthread_detach(pthread_self());
    char *current_version = (char *)argument;
    char *body = NULL;
    size_t body_length = 0;
    int64_t error_code = MR_UPDATE_ERROR_NONE;
    int64_t status = MR_UPDATE_STATUS_ERROR;
    char latest_tag[MR_UPDATE_MAX_TAG_LENGTH + 1U] = "";
    char release_url[MR_UPDATE_MAX_URL_LENGTH + 1U] = "";

    if (fetch_atom(&body, &body_length, &error_code) != 0) {
        status = MR_UPDATE_STATUS_ERROR;
    } else if (parse_atom_release(body, body_length, latest_tag,
                                 sizeof(latest_tag), release_url,
                                 sizeof(release_url)) != 0) {
        error_code = MR_UPDATE_ERROR_RESPONSE;
        status = MR_UPDATE_STATUS_ERROR;
    } else {
        int64_t comparison =
            mr_update_check_compare_versions(current_version, latest_tag);
        if (comparison == -2) {
            error_code = MR_UPDATE_ERROR_VERSION;
            status = MR_UPDATE_STATUS_ERROR;
        } else if (comparison < 0) {
            error_code = MR_UPDATE_ERROR_NONE;
            status = MR_UPDATE_STATUS_AVAILABLE;
        } else {
            error_code = MR_UPDATE_ERROR_NONE;
            status = MR_UPDATE_STATUS_UP_TO_DATE;
        }
    }
    free(body);
    free(current_version);

    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        state.status = status;
        state.error = error_code;
        if (status == MR_UPDATE_STATUS_AVAILABLE ||
            status == MR_UPDATE_STATUS_UP_TO_DATE) {
            snprintf(state.latest_tag, sizeof(state.latest_tag), "%s",
                     latest_tag);
            snprintf(state.release_url, sizeof(state.release_url), "%s",
                     release_url);
        } else {
            state.latest_tag[0] = '\0';
            state.release_url[0] = '\0';
        }
        state.worker_active = 0;
    }
    pthread_mutex_unlock(&state_lock);
    return NULL;
}

int64_t mr_update_check_start(const char *current_version)
{
    if (current_version == NULL ||
        parse_semver(current_version, &(struct semver){0}) != 0) {
        return -1;
    }
    size_t version_length = strlen(current_version);
    char *version_copy = malloc(version_length + 1U);
    if (version_copy == NULL) {
        return -1;
    }
    memcpy(version_copy, current_version, version_length + 1U);

    pthread_mutex_lock(&state_lock);
    if (state.worker_active ||
        state.status == MR_UPDATE_STATUS_CHECKING) {
        pthread_mutex_unlock(&state_lock);
        free(version_copy);
        return 0;
    }
    state.status = MR_UPDATE_STATUS_CHECKING;
    state.error = MR_UPDATE_ERROR_NONE;
    state.latest_tag[0] = '\0';
    state.release_url[0] = '\0';
    state.worker_active = 1;
    pthread_mutex_unlock(&state_lock);

    pthread_t thread;
    if (pthread_create(&thread, NULL, update_worker, version_copy) != 0) {
        free(version_copy);
        pthread_mutex_lock(&state_lock);
        if (state.worker_active) {
            state.worker_active = 0;
            state.status = MR_UPDATE_STATUS_ERROR;
            state.error = MR_UPDATE_ERROR_THREAD;
        }
        pthread_mutex_unlock(&state_lock);
        return -1;
    }
    return 1;
}

int64_t mr_update_check_status(void)
{
    pthread_mutex_lock(&state_lock);
    int64_t status = state.status;
    pthread_mutex_unlock(&state_lock);
    return status;
}

int64_t mr_update_check_error(void)
{
    pthread_mutex_lock(&state_lock);
    int64_t error = state.error;
    pthread_mutex_unlock(&state_lock);
    return error;
}

const char *mr_update_check_latest_tag(void)
{
    static _Thread_local char snapshot[MR_UPDATE_MAX_TAG_LENGTH + 1U];
    pthread_mutex_lock(&state_lock);
    memcpy(snapshot, state.latest_tag, sizeof(snapshot));
    pthread_mutex_unlock(&state_lock);
    return snapshot;
}

const char *mr_update_check_release_url(void)
{
    static _Thread_local char snapshot[MR_UPDATE_MAX_URL_LENGTH + 1U];
    pthread_mutex_lock(&state_lock);
    memcpy(snapshot, state.release_url, sizeof(snapshot));
    pthread_mutex_unlock(&state_lock);
    return snapshot;
}

#ifdef MR_UPDATE_CHECK_TESTING
int64_t mr_update_check_test_reset(void)
{
    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        pthread_mutex_unlock(&state_lock);
        return 0;
    }
    state.status = MR_UPDATE_STATUS_IDLE;
    state.error = MR_UPDATE_ERROR_NONE;
    state.latest_tag[0] = '\0';
    state.release_url[0] = '\0';
    free(test_fetch_body);
    test_fetch_body = NULL;
    test_fetch_body_length = 0;
    free(test_fetch_raw);
    test_fetch_raw = NULL;
    test_fetch_raw_length = 0;
    test_fetch_http_status = 0;
    test_fetch_enabled = 0;
    pthread_mutex_unlock(&state_lock);
    return 1;
}

void mr_update_check_test_set_fetch(int64_t http_status, const char *body)
{
    pthread_mutex_lock(&state_lock);
    free(test_fetch_body);
    test_fetch_body = NULL;
    test_fetch_body_length = 0;
    free(test_fetch_raw);
    test_fetch_raw = NULL;
    test_fetch_raw_length = 0;
    test_fetch_enabled = 1;
    test_fetch_http_status = http_status;
    if (body != NULL) {
        size_t length = strlen(body);
        if (length > MR_UPDATE_MAX_BODY_BYTES) {
            length = MR_UPDATE_MAX_BODY_BYTES;
        }
        test_fetch_body = malloc(length + 1U);
        if (test_fetch_body != NULL) {
            memcpy(test_fetch_body, body, length);
            test_fetch_body[length] = '\0';
            test_fetch_body_length = length;
        }
    }
    pthread_mutex_unlock(&state_lock);
}

void mr_update_check_test_set_raw_fetch(const char *raw)
{
    pthread_mutex_lock(&state_lock);
    free(test_fetch_body);
    test_fetch_body = NULL;
    test_fetch_body_length = 0;
    free(test_fetch_raw);
    test_fetch_raw = NULL;
    test_fetch_raw_length = 0;
    test_fetch_enabled = 1;
    test_fetch_http_status = 200;
    if (raw != NULL) {
        size_t length = strlen(raw);
        if (length > MR_UPDATE_MAX_RAW_BYTES) {
            length = MR_UPDATE_MAX_RAW_BYTES;
        }
        test_fetch_raw = malloc(length + 1U);
        if (test_fetch_raw != NULL) {
            memcpy(test_fetch_raw, raw, length);
            test_fetch_raw[length] = '\0';
            test_fetch_raw_length = length;
        }
    }
    pthread_mutex_unlock(&state_lock);
}
#endif
