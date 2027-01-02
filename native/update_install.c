/* SPDX-License-Identifier: GPL-3.0-or-later */
#define _GNU_SOURCE
#include "update_install.h"
#include "update_check.h"

#include <errno.h>
#include <fcntl.h>
#include <linux/openat2.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <unistd.h>

/* Structural GIO declarations, same header-free ABI idiom as update_check.c. */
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
extern int g_input_stream_close(GInputStream *stream, void *cancellable,
                                GError **error);
extern void g_object_unref(void *object);
extern void g_error_free(GError *error);

extern GInputStream *g_memory_input_stream_new_from_data(const void *data,
                                                         ssize_t length,
                                                         void *destroy);
extern void *g_zlib_decompressor_new(int format);
extern GInputStream *g_converter_input_stream_new(GInputStream *base_stream,
                                                  void *converter);

#define MR_UPDATE_INSTALL_HOST "github.com"
#define MR_UPDATE_INSTALL_PORT 443U
#define MR_UPDATE_INSTALL_REPO_PATH \
    "/MilchstraBe-Endless10/memreduct-linux-zamak/releases/download/"
#define MR_UPDATE_INSTALL_CONNECT_TIMEOUT_SECONDS 10U
#define MR_UPDATE_INSTALL_MAX_TAG_LENGTH 64U
#define MR_UPDATE_INSTALL_MAX_VERSION_LENGTH 64U
#define MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH 160U
#define MR_UPDATE_INSTALL_MAX_HOST_LENGTH 127U
#define MR_UPDATE_INSTALL_MAX_PATH_LENGTH 2048U
#define MR_UPDATE_INSTALL_MAX_LOCATION_LENGTH 2048U
#define MR_UPDATE_INSTALL_MAX_REQUEST_LENGTH 4096U
#define MR_UPDATE_INSTALL_MAX_HEADER_BYTES 32768U
#define MR_UPDATE_INSTALL_MAX_CHECKSUM_BYTES 4096U
#define MR_UPDATE_INSTALL_MAX_CHECKSUM_RAW_BYTES (64U * 1024U)
#define MR_UPDATE_INSTALL_MAX_ARCHIVE_BYTES (32U * 1024U * 1024U)
#define MR_UPDATE_INSTALL_MAX_ARCHIVE_RAW_BYTES \
    (MR_UPDATE_INSTALL_MAX_ARCHIVE_BYTES + 256U * 1024U)
#define MR_UPDATE_INSTALL_MAX_UNCOMPRESSED_BYTES (64U * 1024U * 1024U)
#define MR_UPDATE_INSTALL_MAX_GUI_BYTES (16U * 1024U * 1024U)
#define MR_UPDATE_INSTALL_MAX_MANIFEST_BYTES 16384U
#define MR_UPDATE_INSTALL_MAX_SUMS_BYTES 65536U
#define MR_UPDATE_INSTALL_MAX_REDIRECTS 4
#define MR_UPDATE_INSTALL_MAX_ROOT_LENGTH 4000U
#define MR_UPDATE_INSTALL_PATH_BUFFER 4096U
#define MR_UPDATE_INSTALL_MAX_ASSET_NAME 220U
#define MR_UPDATE_INSTALL_GZIP_FORMAT 1

#define MR_UPDATE_INSTALL_BINARY_NAME "memreduct-zamak"
#define MR_UPDATE_INSTALL_BACKUP_NAME "memreduct-zamak.backup"
#define MR_UPDATE_INSTALL_GUI_ARCHIVE_NAME "memreduct-zamak-production-release"
#define MR_UPDATE_INSTALL_MANIFEST_NAME "production-release-sha256.txt"
#define MR_UPDATE_INSTALL_SUMS_NAME "SHA256SUMS"

struct install_state {
    int64_t status;
    int64_t error;
    int worker_active;
    char installed_path[MR_UPDATE_INSTALL_PATH_BUFFER];
    char sha256[65];
    int64_t backup_present;
};

static pthread_mutex_t state_lock = PTHREAD_MUTEX_INITIALIZER;
static struct install_state state = {
    MR_UPDATE_INSTALL_STATUS_IDLE, MR_UPDATE_INSTALL_ERROR_NONE, 0, "", "", 0
};

#ifdef MR_UPDATE_INSTALL_TESTING
static int test_checksum_fetch_enabled;
static int64_t test_checksum_http_status;
static char *test_checksum_body;
static size_t test_checksum_length;
static int test_archive_fetch_enabled;
static int64_t test_archive_http_status;
static char *test_archive_body;
static size_t test_archive_length;
static char test_install_root[MR_UPDATE_INSTALL_MAX_ROOT_LENGTH + 1U];
static int test_install_root_set;
static int test_install_root_invalid;
static int test_fail_after_backup;
#endif

/* ---------------------------------------------------------------------------
 * SHA-256 (self-contained, FIPS 180-4), same implementation idiom as
 * workingset_helper.c. Used for the tarball digest, embedded manifest binding
 * and read-back verification of the staged user binary.
 * ------------------------------------------------------------------------- */
struct sha256_ctx {
    uint32_t state[8];
    uint64_t bits;
    uint8_t block[64];
    size_t fill;
};

static const uint32_t sha256_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
    0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
    0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
    0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
    0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
    0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
    0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
    0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
    0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

static uint32_t sha256_rotr(uint32_t value, unsigned bits)
{
    return (value >> bits) | (value << (32u - bits));
}

static void sha256_init(struct sha256_ctx *ctx)
{
    ctx->state[0] = 0x6a09e667u;
    ctx->state[1] = 0xbb67ae85u;
    ctx->state[2] = 0x3c6ef372u;
    ctx->state[3] = 0xa54ff53au;
    ctx->state[4] = 0x510e527fu;
    ctx->state[5] = 0x9b05688cu;
    ctx->state[6] = 0x1f83d9abu;
    ctx->state[7] = 0x5be0cd19u;
    ctx->bits = 0;
    ctx->fill = 0;
}

static void sha256_compress(struct sha256_ctx *ctx, const uint8_t *block)
{
    uint32_t w[64];
    uint32_t v[8];
    for (size_t t = 0; t < 16u; t++) {
        w[t] = ((uint32_t)block[t * 4u] << 24) |
               ((uint32_t)block[t * 4u + 1u] << 16) |
               ((uint32_t)block[t * 4u + 2u] << 8) |
               (uint32_t)block[t * 4u + 3u];
    }
    for (size_t t = 16u; t < 64u; t++) {
        uint32_t s0 = sha256_rotr(w[t - 15u], 7) ^
                      sha256_rotr(w[t - 15u], 18) ^ (w[t - 15u] >> 3);
        uint32_t s1 = sha256_rotr(w[t - 2u], 17) ^
                      sha256_rotr(w[t - 2u], 19) ^ (w[t - 2u] >> 10);
        w[t] = w[t - 16u] + s0 + w[t - 7u] + s1;
    }
    for (size_t i = 0; i < 8u; i++) {
        v[i] = ctx->state[i];
    }
    for (size_t t = 0; t < 64u; t++) {
        uint32_t s1 = sha256_rotr(v[4], 6) ^ sha256_rotr(v[4], 11) ^
                      sha256_rotr(v[4], 25);
        uint32_t ch = (v[4] & v[5]) ^ ((~v[4]) & v[6]);
        uint32_t temp1 = v[7] + s1 + ch + sha256_k[t] + w[t];
        uint32_t s0 = sha256_rotr(v[0], 2) ^ sha256_rotr(v[0], 13) ^
                      sha256_rotr(v[0], 22);
        uint32_t maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
        uint32_t temp2 = s0 + maj;
        v[7] = v[6];
        v[6] = v[5];
        v[5] = v[4];
        v[4] = v[3] + temp1;
        v[3] = v[2];
        v[2] = v[1];
        v[1] = v[0];
        v[0] = temp1 + temp2;
    }
    for (size_t i = 0; i < 8u; i++) {
        ctx->state[i] += v[i];
    }
}

static void sha256_update(struct sha256_ctx *ctx, const void *data, size_t len)
{
    const uint8_t *p = (const uint8_t *)data;
    ctx->bits += (uint64_t)len * 8u;
    while (len > 0) {
        size_t take = 64u - ctx->fill;
        if (take > len) {
            take = len;
        }
        memcpy(ctx->block + ctx->fill, p, take);
        ctx->fill += take;
        p += take;
        len -= take;
        if (ctx->fill == 64u) {
            sha256_compress(ctx, ctx->block);
            ctx->fill = 0;
        }
    }
}

static void sha256_final(struct sha256_ctx *ctx, uint8_t out[32])
{
    uint64_t bits = ctx->bits;
    uint8_t pad = 0x80u;
    sha256_update(ctx, &pad, 1u);
    pad = 0x00u;
    while (ctx->fill != 56u) {
        sha256_update(ctx, &pad, 1u);
    }
    uint8_t tail[8];
    for (size_t i = 0; i < 8u; i++) {
        tail[i] = (uint8_t)(bits >> (56u - i * 8u));
    }
    ctx->bits = bits;
    memcpy(ctx->block + ctx->fill, tail, 8u);
    sha256_compress(ctx, ctx->block);
    ctx->fill = 0;
    for (size_t i = 0; i < 8u; i++) {
        out[i * 4u] = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4u + 1u] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4u + 2u] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4u + 3u] = (uint8_t)ctx->state[i];
    }
}

static void sha256_hex(const void *data, size_t length, char out[65])
{
    static const char hex[] = "0123456789abcdef";
    struct sha256_ctx ctx;
    uint8_t digest[32];
    sha256_init(&ctx);
    sha256_update(&ctx, data, length);
    sha256_final(&ctx, digest);
    for (size_t i = 0; i < 32u; i++) {
        out[i * 2u] = hex[digest[i] >> 4];
        out[i * 2u + 1u] = hex[digest[i] & 0x0fu];
    }
    out[64] = '\0';
}

/* ---------------------------------------------------------------------------
 * Small helpers
 * ------------------------------------------------------------------------- */
static int ascii_is_digit(char c)
{
    return c >= '0' && c <= '9';
}

static int ascii_is_alnum(char c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
           (c >= 'A' && c <= 'Z');
}

static int hex_nibble(char c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return 10 + (c - 'a');
    }
    if (c >= 'A' && c <= 'F') {
        return 10 + (c - 'A');
    }
    return -1;
}

static int hash_equal(const char *left, const char *right)
{
    unsigned char difference = 0;
    for (size_t i = 0; i < 64u; i++) {
        difference |= (unsigned char)(left[i] ^ right[i]);
    }
    return difference == 0;
}

static int tag_character_allowed(char c)
{
    return ascii_is_alnum(c) || c == '.' || c == '_' || c == '+' || c == '-';
}

static int prepare_asset_names(const char *tag, const char *current_version,
                               char *version_out, size_t version_capacity,
                               char *tarball_out, size_t tarball_capacity)
{
    if (tag == NULL || current_version == NULL || version_out == NULL ||
        tarball_out == NULL) {
        return -1;
    }
    size_t tag_length = strlen(tag);
    if (tag_length == 0 || tag_length > MR_UPDATE_INSTALL_MAX_TAG_LENGTH) {
        return -1;
    }
    for (size_t i = 0; i < tag_length; i++) {
        if (!tag_character_allowed(tag[i])) {
            return -1;
        }
    }
    if (strstr(tag, "..") != NULL) {
        return -1;
    }
    if (mr_update_check_compare_versions(tag, tag) == -2 ||
        mr_update_check_compare_versions(current_version, current_version) == -2) {
        return -1;
    }
    int64_t comparison = mr_update_check_compare_versions(tag, current_version);
    if (comparison <= 0) {
        return -1;
    }
    const char *version = tag;
    if (version[0] == 'v' || version[0] == 'V') {
        version++;
    }
    size_t version_length = strlen(version);
    if (version_length == 0 ||
        version_length > MR_UPDATE_INSTALL_MAX_VERSION_LENGTH ||
        version_length + 1U > version_capacity) {
        return -1;
    }
    int count = snprintf(tarball_out, tarball_capacity,
                         "memreduct-zamak-%s-x86_64.tar.gz", version);
    if (count <= 0 || (size_t)count >= tarball_capacity ||
        (size_t)count > MR_UPDATE_INSTALL_MAX_ASSET_NAME) {
        return -1;
    }
    memcpy(version_out, version, version_length + 1U);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Checksum and manifest digest parsing
 * ------------------------------------------------------------------------- */
static int parse_digest_line(const char *line, size_t length,
                             const char *expected_name, char out[65],
                             int *matches)
{
    if (line == NULL || expected_name == NULL || out == NULL ||
        matches == NULL || length < 66u) {
        return -1;
    }
    for (size_t i = 0; i < 64u; i++) {
        int nibble = hex_nibble(line[i]);
        if (nibble < 0) {
            return -1;
        }
        out[i] = (char)(nibble < 10 ? '0' + nibble : 'a' + nibble - 10);
    }
    out[64] = '\0';
    if (line[64] != ' ' && line[64] != '\t') {
        return -1;
    }
    size_t position = 65u;
    if (position < length && (line[position] == ' ' || line[position] == '*')) {
        position++;
    }
    if (position >= length) {
        return -1;
    }
    const char *name = line + position;
    size_t name_length = length - position;
    size_t expected_length = strlen(expected_name);
    if (name_length == 0 ||
        name_length > MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH) {
        return -1;
    }
    for (size_t i = 0; i < name_length; i++) {
        unsigned char c = (unsigned char)name[i];
        if (c < 0x21u || c > 0x7eu || c == '/' || c == '\\') {
            return -1;
        }
    }
    *matches = name_length == expected_length &&
               memcmp(name, expected_name, name_length) == 0;
    return 0;
}

static int parse_single_checksum(const char *body, size_t length,
                                 const char *expected_name, char out[65])
{
    if (body == NULL || expected_name == NULL || out == NULL ||
        length == 0 || length > MR_UPDATE_INSTALL_MAX_CHECKSUM_BYTES ||
        strlen(expected_name) > MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH) {
        return -1;
    }
    if (memchr(body, '\0', length) != NULL) {
        return -1;
    }
    size_t position = 0;
    int lines = 0;
    int found = 0;
    char parsed[65];
    while (position < length) {
        size_t start = position;
        while (position < length && body[position] != '\n') {
            position++;
        }
        size_t end = position;
        if (position < length) {
            position++;
        }
        if (end > start && body[end - 1U] == '\r') {
            end--;
        }
        if (end == start) {
            continue;
        }
        lines++;
        int matches = 0;
        if (parse_digest_line(body + start, end - start, expected_name, parsed,
                              &matches) != 0 ||
            !matches) {
            return -1;
        }
        if (found) {
            return -1;
        }
        memcpy(out, parsed, 65u);
        found = 1;
    }
    return lines == 1 && found ? 0 : -1;
}

static int find_digest_entry(const char *body, size_t length,
                             const char *expected_name, char out[65])
{
    if (body == NULL || expected_name == NULL || out == NULL ||
        length == 0 || length > MR_UPDATE_INSTALL_MAX_SUMS_BYTES ||
        strlen(expected_name) > MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH) {
        return -1;
    }
    if (memchr(body, '\0', length) != NULL) {
        return -1;
    }
    size_t position = 0;
    int found = 0;
    char parsed[65];
    while (position < length) {
        size_t start = position;
        while (position < length && body[position] != '\n') {
            position++;
        }
        size_t end = position;
        if (position < length) {
            position++;
        }
        if (end > start && body[end - 1U] == '\r') {
            end--;
        }
        if (end == start) {
            continue;
        }
        int matches = 0;
        if (parse_digest_line(body + start, end - start, expected_name, parsed,
                              &matches) != 0) {
            return -1;
        }
        if (matches) {
            if (found) {
                return -1;
            }
            memcpy(out, parsed, 65u);
            found = 1;
        }
    }
    return found ? 0 : -1;
}

/* ---------------------------------------------------------------------------
 * Bounded HTTPS GET and redirect handling
 * ------------------------------------------------------------------------- */
struct http_result {
    int status_code;
    char *location;
    char *body;
    size_t body_length;
};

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
                            size_t *position, size_t max_body,
                            size_t *chunk_size)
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
    if (value > max_body) {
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
                               size_t max_body, char **body_out,
                               size_t *body_length_out, int64_t *error_out)
{
    unsigned char *decoded = malloc(max_body + 1U);
    if (decoded == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    size_t position = 0;
    size_t out_length = 0;
    while (position < length) {
        size_t chunk_size = 0;
        int chunk_result = parse_chunk_size(data, length, &position, max_body,
                                            &chunk_size);
        if (chunk_result != 0) {
            free(decoded);
            *error_out = chunk_result == -2 ? MR_UPDATE_INSTALL_ERROR_TOO_LARGE
                                            : MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        if (chunk_size == 0) {
            break;
        }
        if (chunk_size > max_body - out_length) {
            free(decoded);
            *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
            return -1;
        }
        if (position + chunk_size > length) {
            free(decoded);
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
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
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        position++;
    }
    decoded[out_length] = '\0';
    *body_out = (char *)decoded;
    *body_length_out = out_length;
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 0;
}

static int parse_http_response(const unsigned char *raw, size_t raw_length,
                               size_t max_body, struct http_result *result,
                               int64_t *error_out)
{
    memset(result, 0, sizeof(*result));
    const char *header_end = find_bytes(raw, raw_length, "\r\n\r\n");
    size_t separator_length = 4U;
    if (header_end == NULL) {
        header_end = find_bytes(raw, raw_length, "\n\n");
        separator_length = 2U;
    }
    if (header_end == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    size_t header_length = (size_t)(header_end - (const char *)raw);
    if (header_length > MR_UPDATE_INSTALL_MAX_HEADER_BYTES) {
        *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
        return -1;
    }
    if (header_length < 12U || memcmp(raw, "HTTP/1.", 7U) != 0 ||
        (raw[7] != '0' && raw[7] != '1')) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    size_t status_pos = 8U;
    if (status_pos >= header_length || raw[status_pos] != ' ') {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    status_pos++;
    if (status_pos + 3U > header_length ||
        !ascii_is_digit((char)raw[status_pos]) ||
        !ascii_is_digit((char)raw[status_pos + 1U]) ||
        !ascii_is_digit((char)raw[status_pos + 2U])) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    int status_code = (raw[status_pos] - '0') * 100 +
                      (raw[status_pos + 1U] - '0') * 10 +
                      (raw[status_pos + 2U] - '0');
    int is_redirect = status_code == 301 || status_code == 302 ||
                      status_code == 303 || status_code == 307 ||
                      status_code == 308;
    if (status_code != 200 && !is_redirect) {
        *error_out = MR_UPDATE_INSTALL_ERROR_HTTP;
        return -1;
    }

    int chunked = 0;
    int have_content_length = 0;
    size_t content_length = 0;
    int have_location = 0;
    char location[MR_UPDATE_INSTALL_MAX_LOCATION_LENGTH + 1U] = "";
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
                if (have_content_length || value_length == 0 ||
                    value_length > 9U) {
                    *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
                    return -1;
                }
                size_t parsed = 0;
                for (size_t i = 0; i < value_length; i++) {
                    if (!ascii_is_digit(value[i])) {
                        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
                        return -1;
                    }
                    parsed = parsed * 10U + (size_t)(value[i] - '0');
                }
                have_content_length = 1;
                content_length = parsed;
            } else if (ascii_case_equal(line, name_length, "location")) {
                if (have_location || value_length == 0 ||
                    value_length > MR_UPDATE_INSTALL_MAX_LOCATION_LENGTH) {
                    *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
                    return -1;
                }
                for (size_t i = 0; i < value_length; i++) {
                    unsigned char c = (unsigned char)value[i];
                    if (c < 0x21u || c > 0x7eu) {
                        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
                        return -1;
                    }
                }
                memcpy(location, value, value_length);
                location[value_length] = '\0';
                have_location = 1;
            }
        }
        line = line_end + 1;
    }

    if (is_redirect) {
        if (!have_location) {
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        result->status_code = status_code;
        result->location = malloc(strlen(location) + 1U);
        if (result->location == NULL) {
            *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
            return -1;
        }
        memcpy(result->location, location, strlen(location) + 1U);
        *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
        return 0;
    }

    const unsigned char *body_start =
        (const unsigned char *)header_end + separator_length;
    size_t body_length = raw_length - (size_t)(body_start - raw);
    if (chunked) {
        int chunk_result = decode_chunked_body(body_start, body_length,
                                               max_body, &result->body,
                                               &result->body_length,
                                               error_out);
        if (chunk_result != 0) {
            return -1;
        }
        result->status_code = status_code;
        *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
        return 0;
    }
    if (have_content_length) {
        if (body_length < content_length) {
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        body_length = content_length;
    }
    if (body_length > max_body) {
        *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
        return -1;
    }
    char *body = malloc(body_length + 1U);
    if (body == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    memcpy(body, body_start, body_length);
    body[body_length] = '\0';
    result->status_code = status_code;
    result->body = body;
    result->body_length = body_length;
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 0;
}

static int normalize_host(const char *raw, size_t length, char *out,
                          size_t capacity)
{
    if (raw == NULL || out == NULL || length == 0 || length >= capacity ||
        length > MR_UPDATE_INSTALL_MAX_HOST_LENGTH) {
        return -1;
    }
    for (size_t i = 0; i < length; i++) {
        char c = raw[i];
        if (c >= 'A' && c <= 'Z') {
            c = (char)(c - 'A' + 'a');
        }
        if (!(ascii_is_alnum(c) || c == '.' || c == '-')) {
            return -1;
        }
        out[i] = c;
    }
    out[length] = '\0';
    if (out[0] == '.' || out[length - 1U] == '.' ||
        strstr(out, "..") != NULL) {
        return -1;
    }
    return 0;
}

static int host_is_trusted(const char *host)
{
    return strcmp(host, "github.com") == 0 ||
           strcmp(host, "release-assets.githubusercontent.com") == 0 ||
           strcmp(host, "objects.githubusercontent.com") == 0;
}

static int resolve_redirect_internal(const char *location, char *host_out,
                                     size_t host_capacity, char *path_out,
                                     size_t path_capacity)
{
    if (location == NULL || host_out == NULL || path_out == NULL ||
        host_capacity == 0 || path_capacity == 0) {
        return -1;
    }
    size_t location_length = strlen(location);
    if (location_length == 0 ||
        location_length > MR_UPDATE_INSTALL_MAX_LOCATION_LENGTH) {
        return -1;
    }
    if (strncmp(location, "https://", 8U) != 0) {
        return -1;
    }
    const char *authority = location + 8U;
    const char *slash = strchr(authority, '/');
    const char *fragment = strchr(authority, '#');
    if (fragment != NULL) {
        return -1;
    }
    size_t authority_length = slash != NULL
                                  ? (size_t)(slash - authority)
                                  : strlen(authority);
    if (normalize_host(authority, authority_length, host_out, host_capacity) != 0 ||
        !host_is_trusted(host_out)) {
        return -1;
    }
    if (slash == NULL) {
        if (strchr(authority, '?') != NULL) {
            return -1;
        }
        if (path_capacity < 2U) {
            return -1;
        }
        path_out[0] = '/';
        path_out[1] = '\0';
        return 0;
    }
    size_t path_length = strlen(slash);
    if (path_length == 0 || path_length >= path_capacity ||
        path_length > MR_UPDATE_INSTALL_MAX_PATH_LENGTH) {
        return -1;
    }
    for (size_t i = 0; i < path_length; i++) {
        unsigned char c = (unsigned char)slash[i];
        if (c < 0x21u || c > 0x7eu || c == '#') {
            return -1;
        }
    }
    memcpy(path_out, slash, path_length + 1U);
    return 0;
}

static int https_get(const char *host, const char *path, size_t max_body,
                     size_t max_raw, struct http_result *result,
                     int64_t *error_out)
{
    if (host == NULL || path == NULL || path[0] != '/' ||
        strlen(host) > MR_UPDATE_INSTALL_MAX_HOST_LENGTH ||
        strlen(path) > MR_UPDATE_INSTALL_MAX_PATH_LENGTH) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    GSocketClient *client = g_socket_client_new();
    if (client == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    g_socket_client_set_tls(client, 1);
    g_socket_client_set_timeout(client, MR_UPDATE_INSTALL_CONNECT_TIMEOUT_SECONDS);
    GError *error = NULL;
    GSocketConnection *connection = g_socket_client_connect_to_host(
        client, host, MR_UPDATE_INSTALL_PORT, NULL, &error);
    if (error != NULL) {
        g_error_free(error);
        error = NULL;
    }
    if (connection == NULL) {
        g_object_unref(client);
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    GSocket *socket = g_socket_connection_get_socket(connection);
    if (socket != NULL) {
        g_socket_set_timeout(socket, MR_UPDATE_INSTALL_CONNECT_TIMEOUT_SECONDS);
    }
    GInputStream *input = g_io_stream_get_input_stream((GIOStream *)connection);
    GOutputStream *output =
        g_io_stream_get_output_stream((GIOStream *)connection);
    char request[MR_UPDATE_INSTALL_MAX_REQUEST_LENGTH];
    int request_length = snprintf(
        request, sizeof(request),
        "GET %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "User-Agent: MemReduct-Zamak\r\n"
        "Accept: application/octet-stream\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n"
        "\r\n",
        path, host);
    if (request_length <= 0 || (size_t)request_length >= sizeof(request)) {
        g_object_unref(connection);
        g_object_unref(client);
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    size_t written = 0;
    int ok = input != NULL && output != NULL &&
             g_output_stream_write_all(output, request, (size_t)request_length,
                                       &written, NULL, &error) != 0 &&
             written == (size_t)request_length;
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
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }

    unsigned char *raw = malloc(max_raw + 1U);
    if (raw == NULL) {
        g_object_unref(connection);
        g_object_unref(client);
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    size_t total = 0;
    int read_failed = 0;
    int too_large = 0;
    while (total < max_raw) {
        ssize_t count = g_input_stream_read(input, raw + total,
                                            max_raw - total, NULL, &error);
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
        if (total == max_raw) {
            too_large = 1;
            break;
        }
    }
    g_object_unref(connection);
    g_object_unref(client);
    if (read_failed) {
        free(raw);
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    if (too_large) {
        free(raw);
        *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
        return -1;
    }
    int parse_result = parse_http_response(raw, total, max_body, result,
                                           error_out);
    free(raw);
    return parse_result;
}

#ifdef MR_UPDATE_INSTALL_TESTING
static int fetch_test_asset(int kind, size_t max_body, char **body_out,
                            size_t *length_out, int64_t *error_out)
{
    int enabled = 0;
    int64_t http_status = 0;
    size_t length = 0;
    const char *source = NULL;
    char *copy = NULL;
    pthread_mutex_lock(&state_lock);
    if (kind == 0) {
        enabled = test_checksum_fetch_enabled;
        http_status = test_checksum_http_status;
        length = test_checksum_length;
        source = test_checksum_body;
    } else {
        enabled = test_archive_fetch_enabled;
        http_status = test_archive_http_status;
        length = test_archive_length;
        source = test_archive_body;
    }
    if (enabled && http_status == 200 && length <= max_body && length > 0 &&
        source != NULL) {
        copy = malloc(length + 1U);
        if (copy != NULL) {
            memcpy(copy, source, length);
            copy[length] = '\0';
        }
    }
    pthread_mutex_unlock(&state_lock);
    if (!enabled) {
        return 0;
    }
    if (http_status == 0) {
        free(copy);
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return 1;
    }
    if (length > max_body) {
        free(copy);
        *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
        return 1;
    }
    if (http_status != 200) {
        free(copy);
        *error_out = MR_UPDATE_INSTALL_ERROR_HTTP;
        return 1;
    }
    if (length > 0 && copy == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return 1;
    }
    if (length == 0) {
        copy = malloc(1U);
        if (copy == NULL) {
            *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
            return 1;
        }
        copy[0] = '\0';
    }
    *body_out = copy;
    *length_out = length;
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 1;
}
#endif

static int fetch_asset(int kind, const char *tag, const char *tarball_name,
                       size_t max_body, size_t max_raw, char **body_out,
                       size_t *length_out, int64_t *error_out)
{
    *body_out = NULL;
    *length_out = 0;
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
#ifdef MR_UPDATE_INSTALL_TESTING
    if (fetch_test_asset(kind, max_body, body_out, length_out, error_out)) {
        return *error_out == MR_UPDATE_INSTALL_ERROR_NONE ? 0 : -1;
    }
#endif
    char filename[MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH + 8U];
    int filename_length;
    if (kind == 0) {
        filename_length = snprintf(filename, sizeof(filename), "%s.sha256",
                                   tarball_name);
    } else {
        filename_length = snprintf(filename, sizeof(filename), "%s",
                                   tarball_name);
    }
    if (filename_length <= 0 ||
        (size_t)filename_length >= sizeof(filename)) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    char host[MR_UPDATE_INSTALL_MAX_HOST_LENGTH + 1U] = MR_UPDATE_INSTALL_HOST;
    char path[MR_UPDATE_INSTALL_MAX_PATH_LENGTH + 1U];
    int path_length = snprintf(path, sizeof(path), "%s%s/%s",
                               MR_UPDATE_INSTALL_REPO_PATH, tag, filename);
    if (path_length <= 0 ||
        (size_t)path_length >= sizeof(path)) {
        *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
        return -1;
    }
    int redirects = 0;
    for (;;) {
        struct http_result result;
        int64_t get_error = MR_UPDATE_INSTALL_ERROR_NONE;
        int get_result = https_get(host, path, max_body, max_raw, &result,
                                   &get_error);
        if (get_result != 0) {
            *error_out = get_error;
            return -1;
        }
        if (result.status_code == 200) {
            *body_out = result.body;
            *length_out = result.body_length;
            free(result.location);
            return 0;
        }
        if (redirects >= MR_UPDATE_INSTALL_MAX_REDIRECTS) {
            free(result.location);
            free(result.body);
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        char next_host[MR_UPDATE_INSTALL_MAX_HOST_LENGTH + 1U];
        char next_path[MR_UPDATE_INSTALL_MAX_PATH_LENGTH + 1U];
        if (result.location == NULL ||
            resolve_redirect_internal(result.location, next_host,
                                      sizeof(next_host), next_path,
                                      sizeof(next_path)) != 0) {
            free(result.location);
            free(result.body);
            *error_out = MR_UPDATE_INSTALL_ERROR_RESPONSE;
            return -1;
        }
        free(result.location);
        free(result.body);
        memcpy(host, next_host, sizeof(host));
        memcpy(path, next_path, sizeof(path));
        redirects++;
    }
}

/* ---------------------------------------------------------------------------
 * Gzip decompression and bounded tar parsing
 * ------------------------------------------------------------------------- */
static int decompress_gzip(const char *input, size_t input_length,
                           char **output, size_t *output_length,
                           int64_t *error_out)
{
    *output = NULL;
    *output_length = 0;
    if (input == NULL || input_length == 0) {
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    GInputStream *memory = g_memory_input_stream_new_from_data(
        input, (ssize_t)input_length, NULL);
    if (memory == NULL) {
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    void *decompressor = g_zlib_decompressor_new(MR_UPDATE_INSTALL_GZIP_FORMAT);
    if (decompressor == NULL) {
        g_object_unref(memory);
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    GInputStream *stream = g_converter_input_stream_new(memory, decompressor);
    if (stream == NULL) {
        g_object_unref(decompressor);
        g_object_unref(memory);
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    size_t capacity = 128U * 1024U;
    size_t length = 0;
    char *buffer = malloc(capacity);
    if (buffer == NULL) {
        g_object_unref(stream);
        g_object_unref(decompressor);
        g_object_unref(memory);
        *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
        return -1;
    }
    unsigned char chunk[65536];
    GError *error = NULL;
    int failed = 0;
    for (;;) {
        ssize_t count = g_input_stream_read(stream, chunk, sizeof(chunk), NULL,
                                            &error);
        if (error != NULL) {
            g_error_free(error);
            error = NULL;
            failed = 1;
            break;
        }
        if (count < 0) {
            failed = 1;
            break;
        }
        if (count == 0) {
            break;
        }
        size_t take = (size_t)count;
        if (take > MR_UPDATE_INSTALL_MAX_UNCOMPRESSED_BYTES - length) {
            free(buffer);
            g_input_stream_close(stream, NULL, NULL);
            g_object_unref(stream);
            g_object_unref(decompressor);
            g_object_unref(memory);
            *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
            return -1;
        }
        if (length + take > capacity) {
            size_t new_capacity = capacity;
            while (new_capacity < length + take) {
                if (new_capacity > MR_UPDATE_INSTALL_MAX_UNCOMPRESSED_BYTES / 2U) {
                    new_capacity = MR_UPDATE_INSTALL_MAX_UNCOMPRESSED_BYTES;
                    break;
                }
                new_capacity *= 2U;
            }
            if (new_capacity < length + take) {
                free(buffer);
                g_input_stream_close(stream, NULL, NULL);
                g_object_unref(stream);
                g_object_unref(decompressor);
                g_object_unref(memory);
                *error_out = MR_UPDATE_INSTALL_ERROR_TOO_LARGE;
                return -1;
            }
            char *grown = realloc(buffer, new_capacity);
            if (grown == NULL) {
                free(buffer);
                g_input_stream_close(stream, NULL, NULL);
                g_object_unref(stream);
                g_object_unref(decompressor);
                g_object_unref(memory);
                *error_out = MR_UPDATE_INSTALL_ERROR_NETWORK;
                return -1;
            }
            buffer = grown;
            capacity = new_capacity;
        }
        memcpy(buffer + length, chunk, take);
        length += take;
    }
    g_input_stream_close(stream, NULL, NULL);
    g_object_unref(stream);
    g_object_unref(decompressor);
    g_object_unref(memory);
    if (failed) {
        free(buffer);
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    *output = buffer;
    *output_length = length;
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 0;
}

struct release_files {
    const unsigned char *gui;
    size_t gui_size;
    const unsigned char *manifest;
    size_t manifest_size;
    const unsigned char *sums;
    size_t sums_size;
    int gui_seen;
    int manifest_seen;
    int sums_seen;
};

static int tar_parse_octal(const unsigned char *field, size_t field_length,
                           size_t *value_out)
{
    size_t i = 0;
    while (i < field_length && field[i] == ' ') {
        i++;
    }
    size_t value = 0;
    size_t digits = 0;
    while (i < field_length && field[i] >= '0' && field[i] <= '7') {
        if (value > (((size_t)-1) >> 3)) {
            return -1;
        }
        value = (value << 3) | (size_t)(field[i] - '0');
        digits++;
        i++;
    }
    if (digits == 0) {
        return -1;
    }
    while (i < field_length && (field[i] == ' ' || field[i] == '\0')) {
        i++;
    }
    if (i != field_length) {
        return -1;
    }
    *value_out = value;
    return 0;
}

static int tar_checksum_valid(const unsigned char *header)
{
    size_t stored = 0;
    if (tar_parse_octal(header + 148U, 8U, &stored) != 0) {
        return 0;
    }
    size_t sum = 0;
    for (size_t i = 0; i < 512u; i++) {
        sum += (i >= 148u && i < 156u) ? (size_t)' ' : (size_t)header[i];
    }
    return sum == stored;
}

static int tar_name_is_safe(const char *name)
{
    if (name == NULL || name[0] == '\0' || name[0] == '/') {
        return 0;
    }
    const char *cursor = name;
    while (*cursor != '\0') {
        const char *start = cursor;
        while (*cursor != '\0' && *cursor != '/') {
            unsigned char c = (unsigned char)*cursor;
            if (c < 0x20u || c == 0x7fu || c == '\\') {
                return 0;
            }
            cursor++;
        }
        size_t segment = (size_t)(cursor - start);
        if (segment == 0 ||
            (segment == 1u && start[0] == '.') ||
            (segment == 2u && start[0] == '.' && start[1] == '.')) {
            return 0;
        }
        if (*cursor == '/') {
            cursor++;
        }
    }
    return 1;
}

static int tar_extract_name(const unsigned char *header, char *out,
                            size_t capacity)
{
    size_t name_length = 0;
    while (name_length < 100u && header[name_length] != '\0') {
        name_length++;
    }
    if (name_length == 0) {
        return -1;
    }
    int ustar = header[257] == 'u' && header[258] == 's' &&
                header[259] == 't' && header[260] == 'a' &&
                header[261] == 'r';
    size_t prefix_length = 0;
    if (ustar) {
        while (prefix_length < 155u && header[345u + prefix_length] != '\0') {
            prefix_length++;
        }
    }
    size_t total = prefix_length > 0
                       ? prefix_length + 1u + name_length
                       : name_length;
    if (total >= capacity) {
        return -1;
    }
    if (prefix_length > 0) {
        memcpy(out, header + 345U, prefix_length);
        out[prefix_length] = '/';
        memcpy(out + prefix_length + 1U, header, name_length);
        out[total] = '\0';
    } else {
        memcpy(out, header, name_length);
        out[total] = '\0';
    }
    return tar_name_is_safe(out) ? 0 : -1;
}

static int parse_release_tar(const char *tar, size_t tar_length,
                             const char *root_prefix,
                             struct release_files *files,
                             int64_t *error_out)
{
    memset(files, 0, sizeof(*files));
    if (tar == NULL || root_prefix == NULL || tar_length < 512u ||
        tar_length % 512u != 0) {
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    char gui_name[320];
    char manifest_name[320];
    char sums_name[320];
    int gui_count = snprintf(gui_name, sizeof(gui_name), "%s%s", root_prefix,
                             MR_UPDATE_INSTALL_GUI_ARCHIVE_NAME);
    int manifest_count = snprintf(manifest_name, sizeof(manifest_name), "%s%s",
                                  root_prefix,
                                  MR_UPDATE_INSTALL_MANIFEST_NAME);
    int sums_count = snprintf(sums_name, sizeof(sums_name), "%s%s", root_prefix,
                              MR_UPDATE_INSTALL_SUMS_NAME);
    if (gui_count <= 0 || (size_t)gui_count >= sizeof(gui_name) ||
        manifest_count <= 0 ||
        (size_t)manifest_count >= sizeof(manifest_name) || sums_count <= 0 ||
        (size_t)sums_count >= sizeof(sums_name)) {
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    size_t offset = 0;
    while (offset + 512u <= tar_length) {
        const unsigned char *header =
            (const unsigned char *)tar + offset;
        int all_zero = 1;
        for (size_t i = 0; i < 512u; i++) {
            if (header[i] != 0) {
                all_zero = 0;
                break;
            }
        }
        if (all_zero) {
            break;
        }
        if (!tar_checksum_valid(header)) {
            *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
            return -1;
        }
        size_t size = 0;
        if (tar_parse_octal(header + 124U, 12U, &size) != 0 ||
            size > tar_length - offset - 512u) {
            *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
            return -1;
        }
        size_t padded = (size + 511u) & ~(size_t)511u;
        if (padded > tar_length - offset - 512u) {
            *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
            return -1;
        }
        char name[320];
        if (tar_extract_name(header, name, sizeof(name)) != 0) {
            *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
            return -1;
        }
        unsigned char type = header[156];
        if (type == 'L' || type == 'K' || type == 'x' || type == 'g') {
            *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
            return -1;
        }
        int regular = type == '0' || type == '\0';
        const unsigned char *data =
            (const unsigned char *)tar + offset + 512u;
        if (strcmp(name, gui_name) == 0) {
            if (!regular || files->gui_seen || size == 0 ||
                size > MR_UPDATE_INSTALL_MAX_GUI_BYTES) {
                *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
                return -1;
            }
            files->gui = data;
            files->gui_size = size;
            files->gui_seen = 1;
        } else if (strcmp(name, manifest_name) == 0) {
            if (!regular || files->manifest_seen || size == 0 ||
                size > MR_UPDATE_INSTALL_MAX_MANIFEST_BYTES) {
                *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
                return -1;
            }
            files->manifest = data;
            files->manifest_size = size;
            files->manifest_seen = 1;
        } else if (strcmp(name, sums_name) == 0) {
            if (!regular || files->sums_seen || size == 0 ||
                size > MR_UPDATE_INSTALL_MAX_SUMS_BYTES) {
                *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
                return -1;
            }
            files->sums = data;
            files->sums_size = size;
            files->sums_seen = 1;
        }
        offset += 512u + padded;
    }
    if (!files->gui_seen || !files->manifest_seen || !files->sums_seen) {
        *error_out = MR_UPDATE_INSTALL_ERROR_ARCHIVE;
        return -1;
    }
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 0;
}

static int verify_release_files(const struct release_files *files,
                                char gui_hash_out[65], int64_t *error_out)
{
    char gui_hash[65];
    char manifest_hash[65];
    char sums_gui[65];
    char sums_manifest[65];
    char manifest_gui[65];
    sha256_hex(files->gui, files->gui_size, gui_hash);
    sha256_hex(files->manifest, files->manifest_size, manifest_hash);
    if (find_digest_entry((const char *)files->sums, files->sums_size,
                          MR_UPDATE_INSTALL_GUI_ARCHIVE_NAME, sums_gui) != 0 ||
        find_digest_entry((const char *)files->sums, files->sums_size,
                          MR_UPDATE_INSTALL_MANIFEST_NAME, sums_manifest) != 0 ||
        find_digest_entry((const char *)files->manifest, files->manifest_size,
                          MR_UPDATE_INSTALL_GUI_ARCHIVE_NAME, manifest_gui) != 0) {
        *error_out = MR_UPDATE_INSTALL_ERROR_MANIFEST;
        return -1;
    }
    if (!hash_equal(gui_hash, sums_gui) ||
        !hash_equal(manifest_hash, sums_manifest) ||
        !hash_equal(gui_hash, manifest_gui)) {
        *error_out = MR_UPDATE_INSTALL_ERROR_MANIFEST;
        return -1;
    }
    memcpy(gui_hash_out, gui_hash, 65u);
    *error_out = MR_UPDATE_INSTALL_ERROR_NONE;
    return 0;
}

/* ---------------------------------------------------------------------------
 * Safe user-level atomic install
 * ------------------------------------------------------------------------- */
static int path_is_lexically_safe(const char *path)
{
    if (path == NULL || path[0] != '/') {
        return 0;
    }
    const char *cursor = path + 1;
    while (*cursor != '\0') {
        while (*cursor == '/') {
            cursor++;
        }
        if (*cursor == '\0') {
            break;
        }
        const char *start = cursor;
        while (*cursor != '\0' && *cursor != '/') {
            unsigned char c = (unsigned char)*cursor;
            if (c < 0x20u || c == 0x7fu) {
                return 0;
            }
            cursor++;
        }
        size_t length = (size_t)(cursor - start);
        if ((length == 1u && start[0] == '.') ||
            (length == 2u && start[0] == '.' && start[1] == '.')) {
            return 0;
        }
    }
    return 1;
}

static int copy_root_path(const char *root, char *out, size_t capacity)
{
    if (root == NULL || out == NULL || capacity == 0 ||
        !path_is_lexically_safe(root)) {
        return -1;
    }
    size_t length = strlen(root);
    if (length == 0 || length > MR_UPDATE_INSTALL_MAX_ROOT_LENGTH) {
        return -1;
    }
    while (length > 1u && root[length - 1u] == '/') {
        length--;
    }
    if (length <= 1u || length + 1u > capacity) {
        return -1;
    }
    memcpy(out, root, length);
    out[length] = '\0';
    return 0;
}

static int resolve_install_root(char *out, size_t capacity)
{
#ifdef MR_UPDATE_INSTALL_TESTING
    char test_root[MR_UPDATE_INSTALL_MAX_ROOT_LENGTH + 1U];
    pthread_mutex_lock(&state_lock);
    int root_set = test_install_root_set;
    int root_invalid = test_install_root_invalid;
    memcpy(test_root, test_install_root, sizeof(test_root));
    pthread_mutex_unlock(&state_lock);
    if (root_set) {
        if (root_invalid) {
            return -1;
        }
        return copy_root_path(test_root, out, capacity);
    }
#endif
    return copy_root_path(getenv("HOME"), out, capacity);
}

/* Use openat2 where present. Only ENOSYS permits the fixed-basename openat
   fallback, same pattern as autostart_store.c. */
static int safe_openat(int directory_fd, const char *name, int flags,
                       mode_t mode)
{
#ifdef SYS_openat2
    struct open_how how;
    memset(&how, 0, sizeof(how));
    how.flags = (uint64_t)flags;
    how.mode = (flags & (O_CREAT | O_TMPFILE)) != 0 ? (uint64_t)mode : 0;
    how.resolve = RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_SYMLINKS;
    int fd = (int)syscall(SYS_openat2, directory_fd, name, &how, sizeof(how));
    if (fd >= 0 || errno != ENOSYS) {
        return fd;
    }
#else
    errno = ENOSYS;
#endif
    return openat(directory_fd, name, flags | O_CLOEXEC | O_NOFOLLOW, mode);
}

static int fsync_directory(int fd)
{
    int result;
    do {
        result = fsync(fd);
    } while (result == -1 && errno == EINTR);
    return result;
}

static int open_install_root(const char *root)
{
    int fd = open(root, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (fd == -1) {
        return -1;
    }
    struct stat info;
    if (fstat(fd, &info) == -1 || !S_ISDIR(info.st_mode) ||
        info.st_uid != geteuid() ||
        (info.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        (void)close(fd);
        return -1;
    }
    return fd;
}

static int open_or_create_child_dir(int parent_fd, const char *name,
                                    int *out_fd)
{
    *out_fd = -1;
    for (int attempt = 0; attempt < 4; attempt++) {
        struct stat before;
        if (fstatat(parent_fd, name, &before, AT_SYMLINK_NOFOLLOW) == 0) {
            if (!S_ISDIR(before.st_mode) || before.st_uid != geteuid() ||
                (before.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
                return MR_UPDATE_INSTALL_ERROR_TARGET;
            }
            int fd = safe_openat(parent_fd, name,
                                 O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW,
                                 0);
            if (fd == -1) {
                if (errno == ENOENT) {
                    continue;
                }
                return errno == ELOOP ? MR_UPDATE_INSTALL_ERROR_TARGET
                                      : MR_UPDATE_INSTALL_ERROR_IO;
            }
            struct stat after;
            if (fstat(fd, &after) == -1 || before.st_dev != after.st_dev ||
                before.st_ino != after.st_ino) {
                (void)close(fd);
                return MR_UPDATE_INSTALL_ERROR_TARGET;
            }
            *out_fd = fd;
            return MR_UPDATE_INSTALL_ERROR_NONE;
        }
        if (errno != ENOENT) {
            return MR_UPDATE_INSTALL_ERROR_IO;
        }
        if (mkdirat(parent_fd, name, 0755) == -1) {
            if (errno == EEXIST) {
                continue;
            }
            return MR_UPDATE_INSTALL_ERROR_IO;
        }
    }
    return MR_UPDATE_INSTALL_ERROR_TARGET;
}

static int inspect_install_entry(int directory_fd, const char *name,
                                 struct stat *out)
{
    struct stat info;
    if (fstatat(directory_fd, name, &info, AT_SYMLINK_NOFOLLOW) == -1) {
        if (errno == ENOENT) {
            return 0;
        }
        return -MR_UPDATE_INSTALL_ERROR_IO;
    }
    if (!S_ISREG(info.st_mode) || info.st_uid != geteuid() ||
        (info.st_mode & (S_IWGRP | S_IWOTH)) != 0) {
        return -MR_UPDATE_INSTALL_ERROR_TARGET;
    }
    if (out != NULL) {
        *out = info;
    }
    return 1;
}

static int write_all_fd(int fd, const void *bytes, size_t length)
{
    const unsigned char *data = (const unsigned char *)bytes;
    size_t written = 0;
    while (written < length) {
        ssize_t result = write(fd, data + written, length - written);
        if (result == -1) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (result == 0) {
            errno = EIO;
            return -1;
        }
        written += (size_t)result;
    }
    return 0;
}

static int hash_fd_hex(int fd, char out[65])
{
    if (lseek(fd, 0, SEEK_SET) == (off_t)-1) {
        return -1;
    }
    struct sha256_ctx ctx;
    sha256_init(&ctx);
    unsigned char buffer[65536];
    for (;;) {
        ssize_t count = read(fd, buffer, sizeof(buffer));
        if (count < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (count == 0) {
            break;
        }
        sha256_update(&ctx, buffer, (size_t)count);
    }
    static const char hex[] = "0123456789abcdef";
    uint8_t digest[32];
    sha256_final(&ctx, digest);
    for (size_t i = 0; i < 32u; i++) {
        out[i * 2u] = hex[digest[i] >> 4];
        out[i * 2u + 1u] = hex[digest[i] & 0x0fu];
    }
    out[64] = '\0';
    return 0;
}

#ifdef MR_UPDATE_INSTALL_TESTING
static int test_fail_after_backup_enabled(void)
{
    pthread_mutex_lock(&state_lock);
    int enabled = test_fail_after_backup;
    pthread_mutex_unlock(&state_lock);
    return enabled;
}
#endif

static int64_t install_gui_binary(const unsigned char *gui, size_t gui_size,
                                  const char *expected_hash, char *path_out,
                                  size_t path_capacity, char *sha_out,
                                  size_t sha_capacity, int64_t *backup_out)
{
    if (gui == NULL || gui_size == 0 ||
        gui_size > MR_UPDATE_INSTALL_MAX_GUI_BYTES ||
        expected_hash == NULL || strlen(expected_hash) != 64u ||
        path_out == NULL || sha_out == NULL || backup_out == NULL ||
        path_capacity == 0 || sha_capacity < 65u) {
        return MR_UPDATE_INSTALL_ERROR_ARGUMENT;
    }
    char root[MR_UPDATE_INSTALL_MAX_ROOT_LENGTH + 1U];
    if (resolve_install_root(root, sizeof(root)) != 0) {
        return MR_UPDATE_INSTALL_ERROR_TARGET;
    }
    char path[MR_UPDATE_INSTALL_PATH_BUFFER];
    int path_length = snprintf(path, sizeof(path), "%s/.local/bin/%s", root,
                               MR_UPDATE_INSTALL_BINARY_NAME);
    if (path_length <= 0 || (size_t)path_length >= sizeof(path) ||
        (size_t)path_length >= path_capacity ||
        !path_is_lexically_safe(path)) {
        return MR_UPDATE_INSTALL_ERROR_TARGET;
    }

    int64_t error_code = MR_UPDATE_INSTALL_ERROR_NONE;
    int bin_fd = -1;
    int temp_fd = -1;
    char temporary[128] = "";
    int root_fd = open_install_root(root);
    if (root_fd == -1) {
        return MR_UPDATE_INSTALL_ERROR_TARGET;
    }
    int local_fd = -1;
    error_code = open_or_create_child_dir(root_fd, ".local", &local_fd);
    (void)close(root_fd);
    if (error_code != MR_UPDATE_INSTALL_ERROR_NONE) {
        return error_code;
    }
    error_code = open_or_create_child_dir(local_fd, "bin", &bin_fd);
    (void)close(local_fd);
    if (error_code != MR_UPDATE_INSTALL_ERROR_NONE) {
        return error_code;
    }

    struct stat target_info;
    int existing = inspect_install_entry(bin_fd, MR_UPDATE_INSTALL_BINARY_NAME,
                                         &target_info);
    if (existing < 0) {
        error_code = -existing;
        goto cleanup;
    }
    if (existing == 1) {
        int backup_state = inspect_install_entry(
            bin_fd, MR_UPDATE_INSTALL_BACKUP_NAME, NULL);
        if (backup_state < 0) {
            error_code = -backup_state;
            goto cleanup;
        }
    }

    for (int attempt = 0; attempt < 64; attempt++) {
        int count = snprintf(temporary, sizeof(temporary),
                             ".memreduct-zamak.install.tmp.%ld.%d",
                             (long)getpid(), attempt);
        if (count <= 0 || (size_t)count >= sizeof(temporary)) {
            error_code = MR_UPDATE_INSTALL_ERROR_IO;
            goto cleanup;
        }
        temp_fd = safe_openat(
            bin_fd, temporary,
            O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0700);
        if (temp_fd >= 0) {
            break;
        }
        if (errno != EEXIST) {
            error_code = MR_UPDATE_INSTALL_ERROR_IO;
            goto cleanup;
        }
    }
    if (temp_fd == -1) {
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    if (write_all_fd(temp_fd, gui, gui_size) != 0 ||
        fchmod(temp_fd, 0755) != 0) {
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    int sync_result;
    do {
        sync_result = fsync(temp_fd);
    } while (sync_result == -1 && errno == EINTR);
    if (sync_result != 0) {
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    if (close(temp_fd) == -1) {
        temp_fd = -1;
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    temp_fd = -1;

    int verify_fd = safe_openat(bin_fd, temporary,
                                O_RDONLY | O_CLOEXEC | O_NOFOLLOW, 0);
    if (verify_fd == -1) {
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    struct stat staged;
    char staged_hash[65];
    int verify_ok = fstat(verify_fd, &staged) == 0 &&
                    S_ISREG(staged.st_mode) &&
                    staged.st_uid == geteuid() &&
                    staged.st_size >= 0 &&
                    (uint64_t)staged.st_size == (uint64_t)gui_size &&
                    hash_fd_hex(verify_fd, staged_hash) == 0 &&
                    hash_equal(staged_hash, expected_hash);
    if (close(verify_fd) == -1) {
        verify_ok = 0;
    }
    if (!verify_ok) {
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }

    int backup_moved = 0;
    if (existing == 1) {
        if (renameat(bin_fd, MR_UPDATE_INSTALL_BINARY_NAME, bin_fd,
                     MR_UPDATE_INSTALL_BACKUP_NAME) == -1) {
            error_code = MR_UPDATE_INSTALL_ERROR_IO;
            goto cleanup;
        }
        backup_moved = 1;
#ifdef MR_UPDATE_INSTALL_TESTING
        if (test_fail_after_backup_enabled()) {
            (void)renameat(bin_fd, MR_UPDATE_INSTALL_BACKUP_NAME, bin_fd,
                           MR_UPDATE_INSTALL_BINARY_NAME);
            (void)fsync_directory(bin_fd);
            error_code = MR_UPDATE_INSTALL_ERROR_IO;
            goto cleanup;
        }
#endif
    }
    if (renameat(bin_fd, temporary, bin_fd, MR_UPDATE_INSTALL_BINARY_NAME) ==
        -1) {
        if (backup_moved) {
            (void)renameat(bin_fd, MR_UPDATE_INSTALL_BACKUP_NAME, bin_fd,
                           MR_UPDATE_INSTALL_BINARY_NAME);
        }
        (void)fsync_directory(bin_fd);
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    if (fsync_directory(bin_fd) != 0) {
        (void)unlinkat(bin_fd, MR_UPDATE_INSTALL_BINARY_NAME, 0);
        if (backup_moved) {
            (void)renameat(bin_fd, MR_UPDATE_INSTALL_BACKUP_NAME, bin_fd,
                           MR_UPDATE_INSTALL_BINARY_NAME);
        }
        (void)fsync_directory(bin_fd);
        error_code = MR_UPDATE_INSTALL_ERROR_IO;
        goto cleanup;
    }
    memcpy(path_out, path, (size_t)path_length + 1U);
    memcpy(sha_out, expected_hash, 65u);
    *backup_out = backup_moved ? 1 : 0;
    error_code = MR_UPDATE_INSTALL_ERROR_NONE;

cleanup:
    if (temp_fd >= 0) {
        (void)close(temp_fd);
    }
    if (temporary[0] != '\0') {
        (void)unlinkat(bin_fd, temporary, 0);
    }
    if (bin_fd >= 0) {
        (void)close(bin_fd);
    }
    return error_code;
}

/* ---------------------------------------------------------------------------
 * Worker and public API
 * ------------------------------------------------------------------------- */
struct install_job {
    char tag[MR_UPDATE_INSTALL_MAX_TAG_LENGTH + 1U];
    char current_version[MR_UPDATE_INSTALL_MAX_VERSION_LENGTH + 1U];
};

static void update_worker_status(int64_t status)
{
    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        state.status = status;
    }
    pthread_mutex_unlock(&state_lock);
}

static void finish_worker(int64_t status, int64_t error, const char *path,
                          const char *sha256, int64_t backup_present)
{
    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        state.status = status;
        state.error = error;
        snprintf(state.installed_path, sizeof(state.installed_path), "%s",
                 path != NULL ? path : "");
        snprintf(state.sha256, sizeof(state.sha256), "%s",
                 sha256 != NULL ? sha256 : "");
        state.backup_present = backup_present;
        state.worker_active = 0;
    }
    pthread_mutex_unlock(&state_lock);
}

static void *install_worker(void *argument)
{
    pthread_detach(pthread_self());
    struct install_job *job = (struct install_job *)argument;
    int64_t error_code = MR_UPDATE_INSTALL_ERROR_NONE;
    int64_t terminal_status = MR_UPDATE_INSTALL_STATUS_ERROR;
    char installed_path[MR_UPDATE_INSTALL_PATH_BUFFER] = "";
    char installed_sha[65] = "";
    int64_t backup_present = 0;
    char *checksum_body = NULL;
    size_t checksum_length = 0;
    char *archive_body = NULL;
    size_t archive_length = 0;
    char *tar_data = NULL;
    size_t tar_length = 0;
    struct release_files files;
    memset(&files, 0, sizeof(files));

    char version[MR_UPDATE_INSTALL_MAX_VERSION_LENGTH + 1U] = "";
    char tarball_name[MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH + 1U] = "";
    if (prepare_asset_names(job->tag, job->current_version, version,
                            sizeof(version), tarball_name,
                            sizeof(tarball_name)) != 0) {
        error_code = MR_UPDATE_INSTALL_ERROR_ARGUMENT;
        goto finish;
    }

    update_worker_status(MR_UPDATE_INSTALL_STATUS_DOWNLOADING_CHECKSUM);
    if (fetch_asset(0, job->tag, tarball_name,
                    MR_UPDATE_INSTALL_MAX_CHECKSUM_BYTES,
                    MR_UPDATE_INSTALL_MAX_CHECKSUM_RAW_BYTES, &checksum_body,
                    &checksum_length, &error_code) != 0) {
        goto finish;
    }
    char expected_tarball_hash[65];
    if (parse_single_checksum(checksum_body, checksum_length, tarball_name,
                              expected_tarball_hash) != 0) {
        error_code = MR_UPDATE_INSTALL_ERROR_CHECKSUM_FORMAT;
        goto finish;
    }

    update_worker_status(MR_UPDATE_INSTALL_STATUS_DOWNLOADING_ARCHIVE);
    if (fetch_asset(1, job->tag, tarball_name,
                    MR_UPDATE_INSTALL_MAX_ARCHIVE_BYTES,
                    MR_UPDATE_INSTALL_MAX_ARCHIVE_RAW_BYTES, &archive_body,
                    &archive_length, &error_code) != 0) {
        goto finish;
    }

    update_worker_status(MR_UPDATE_INSTALL_STATUS_VERIFYING);
    char archive_hash[65];
    sha256_hex(archive_body, archive_length, archive_hash);
    if (!hash_equal(archive_hash, expected_tarball_hash)) {
        error_code = MR_UPDATE_INSTALL_ERROR_CHECKSUM_MISMATCH;
        goto finish;
    }
    if (decompress_gzip(archive_body, archive_length, &tar_data, &tar_length,
                        &error_code) != 0) {
        goto finish;
    }
    char root_prefix[MR_UPDATE_INSTALL_MAX_VERSION_LENGTH + 64U];
    int root_count = snprintf(root_prefix, sizeof(root_prefix),
                              "memreduct-zamak-%s-x86_64/", version);
    if (root_count <= 0 || (size_t)root_count >= sizeof(root_prefix)) {
        error_code = MR_UPDATE_INSTALL_ERROR_ARGUMENT;
        goto finish;
    }
    if (parse_release_tar(tar_data, tar_length, root_prefix, &files,
                          &error_code) != 0) {
        goto finish;
    }
    char gui_hash[65];
    if (verify_release_files(&files, gui_hash, &error_code) != 0) {
        goto finish;
    }

    update_worker_status(MR_UPDATE_INSTALL_STATUS_INSTALLING);
    int64_t install_result = install_gui_binary(
        files.gui, files.gui_size, gui_hash, installed_path,
        sizeof(installed_path), installed_sha, sizeof(installed_sha),
        &backup_present);
    if (install_result != MR_UPDATE_INSTALL_ERROR_NONE) {
        error_code = install_result;
        goto finish;
    }
    terminal_status = MR_UPDATE_INSTALL_STATUS_INSTALLED;
    error_code = MR_UPDATE_INSTALL_ERROR_NONE;

finish:
    free(checksum_body);
    free(archive_body);
    free(tar_data);
    free(job);
    finish_worker(terminal_status, error_code, installed_path, installed_sha,
                  backup_present);
    return NULL;
}

int64_t mr_update_install_start(const char *tag, const char *current_version)
{
    char version[MR_UPDATE_INSTALL_MAX_VERSION_LENGTH + 1U];
    char tarball_name[MR_UPDATE_INSTALL_MAX_FILENAME_LENGTH + 1U];
    if (prepare_asset_names(tag, current_version, version, sizeof(version),
                            tarball_name, sizeof(tarball_name)) != 0) {
        return -1;
    }
    struct install_job *job = malloc(sizeof(*job));
    if (job == NULL) {
        return -1;
    }
    memset(job, 0, sizeof(*job));
    memcpy(job->tag, tag, strlen(tag) + 1U);
    memcpy(job->current_version, current_version, strlen(current_version) + 1U);

    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        pthread_mutex_unlock(&state_lock);
        free(job);
        return 0;
    }
    state.status = MR_UPDATE_INSTALL_STATUS_DOWNLOADING_CHECKSUM;
    state.error = MR_UPDATE_INSTALL_ERROR_NONE;
    state.installed_path[0] = '\0';
    state.sha256[0] = '\0';
    state.backup_present = 0;
    state.worker_active = 1;
    pthread_mutex_unlock(&state_lock);

    pthread_t thread;
    if (pthread_create(&thread, NULL, install_worker, job) != 0) {
        free(job);
        pthread_mutex_lock(&state_lock);
        if (state.worker_active) {
            state.worker_active = 0;
            state.status = MR_UPDATE_INSTALL_STATUS_ERROR;
            state.error = MR_UPDATE_INSTALL_ERROR_THREAD;
        }
        pthread_mutex_unlock(&state_lock);
        return -1;
    }
    return 1;
}

int64_t mr_update_install_status(void)
{
    pthread_mutex_lock(&state_lock);
    int64_t status = state.status;
    pthread_mutex_unlock(&state_lock);
    return status;
}

int64_t mr_update_install_error(void)
{
    pthread_mutex_lock(&state_lock);
    int64_t error = state.error;
    pthread_mutex_unlock(&state_lock);
    return error;
}

const char *mr_update_install_installed_path(void)
{
    static _Thread_local char snapshot[MR_UPDATE_INSTALL_PATH_BUFFER];
    pthread_mutex_lock(&state_lock);
    memcpy(snapshot, state.installed_path, sizeof(snapshot));
    pthread_mutex_unlock(&state_lock);
    return snapshot;
}

const char *mr_update_install_sha256(void)
{
    static _Thread_local char snapshot[65];
    pthread_mutex_lock(&state_lock);
    memcpy(snapshot, state.sha256, sizeof(snapshot));
    pthread_mutex_unlock(&state_lock);
    return snapshot;
}

int64_t mr_update_install_backup_present(void)
{
    pthread_mutex_lock(&state_lock);
    int64_t present = state.backup_present;
    pthread_mutex_unlock(&state_lock);
    return present;
}

#ifdef MR_UPDATE_INSTALL_TESTING
int64_t mr_update_install_test_reset(void)
{
    pthread_mutex_lock(&state_lock);
    if (state.worker_active) {
        pthread_mutex_unlock(&state_lock);
        return 0;
    }
    state.status = MR_UPDATE_INSTALL_STATUS_IDLE;
    state.error = MR_UPDATE_INSTALL_ERROR_NONE;
    state.installed_path[0] = '\0';
    state.sha256[0] = '\0';
    state.backup_present = 0;
    free(test_checksum_body);
    test_checksum_body = NULL;
    test_checksum_length = 0;
    test_checksum_http_status = 0;
    test_checksum_fetch_enabled = 0;
    free(test_archive_body);
    test_archive_body = NULL;
    test_archive_length = 0;
    test_archive_http_status = 0;
    test_archive_fetch_enabled = 0;
    test_install_root[0] = '\0';
    test_install_root_set = 0;
    test_install_root_invalid = 0;
    test_fail_after_backup = 0;
    pthread_mutex_unlock(&state_lock);
    return 1;
}

void mr_update_install_test_set_checksum_fetch(int64_t http_status,
                                               const char *body)
{
    pthread_mutex_lock(&state_lock);
    free(test_checksum_body);
    test_checksum_body = NULL;
    test_checksum_length = 0;
    test_checksum_fetch_enabled = 1;
    test_checksum_http_status = http_status;
    if (body != NULL) {
        size_t length = strlen(body);
        test_checksum_length = length;
        if (length <= MR_UPDATE_INSTALL_MAX_CHECKSUM_BYTES + 1U) {
            test_checksum_body = malloc(length + 1U);
            if (test_checksum_body != NULL) {
                memcpy(test_checksum_body, body, length + 1U);
            }
        }
    }
    pthread_mutex_unlock(&state_lock);
}

void mr_update_install_test_set_archive_fetch(int64_t http_status,
                                              const void *body,
                                              size_t body_length)
{
    pthread_mutex_lock(&state_lock);
    free(test_archive_body);
    test_archive_body = NULL;
    test_archive_length = 0;
    test_archive_fetch_enabled = 1;
    test_archive_http_status = http_status;
    test_archive_length = body_length;
    if (body != NULL && body_length <= MR_UPDATE_INSTALL_MAX_ARCHIVE_BYTES + 1U) {
        test_archive_body = malloc(body_length + 1U);
        if (test_archive_body != NULL) {
            if (body_length > 0) {
                memcpy(test_archive_body, body, body_length);
            }
            test_archive_body[body_length] = '\0';
        }
    }
    pthread_mutex_unlock(&state_lock);
}

void mr_update_install_test_set_install_root(const char *root)
{
    pthread_mutex_lock(&state_lock);
    test_install_root[0] = '\0';
    test_install_root_set = 0;
    test_install_root_invalid = 0;
    if (root != NULL) {
        size_t length = strlen(root);
        if (length > 0) {
            test_install_root_set = 1;
            if (length <= MR_UPDATE_INSTALL_MAX_ROOT_LENGTH) {
                memcpy(test_install_root, root, length + 1U);
            } else {
                test_install_root_invalid = 1;
            }
        }
    }
    pthread_mutex_unlock(&state_lock);
}

void mr_update_install_test_fail_after_backup(int64_t enabled)
{
    pthread_mutex_lock(&state_lock);
    test_fail_after_backup = enabled != 0 ? 1 : 0;
    pthread_mutex_unlock(&state_lock);
}

int64_t mr_update_install_test_resolve_redirect(const char *location,
                                                char *host_out,
                                                size_t host_capacity,
                                                char *path_out,
                                                size_t path_capacity)
{
    return resolve_redirect_internal(location, host_out, host_capacity,
                                     path_out, path_capacity);
}
#endif
