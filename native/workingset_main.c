/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * workingset_main — the pkexec entry point of the Q18-C workingset helper.
 *
 * SHAPE: one request per process. The fixed argv form is
 *
 *     memreduct-zamak-workingset-helper --request
 *
 * and the mr_workingset_request struct is read from stdin as its exact
 * sizeof() bytes. Design doc §2 fixes this protocol ("struct
 * mr_workingset_request 定长结构 + MR_WORKINGSET_PROTOCOL_VERSION"), and the
 * same pattern keeps the door shut on everything an argv could have carried:
 * there is no shell, no exec, no path argument, no signal, no retry loop.
 *
 * The invoking user's real uid comes from pkexec's environment. Under pkexec
 * the helper runs as root with the ORIGINAL_USER / INVOKING_UID environment
 * records; this entry point takes the uid from INVOKING_UID when pkexec
 * provided one and falls back to getuid() otherwise (getuid() is correct
 * whenever the helper was started by the user directly, e.g. in a test run).
 * The request struct's caller_uid field is never used as authority here.
 *
 * The binary exits after exactly one request, whatever the outcome.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "workingset_helper.h"

static uint32_t invoking_uid_from_environment(void)
{
#ifdef MEMREDUCT_TESTING
    const char *override = getenv("MEMREDUCT_TEST_INVOKING_UID");
    if (override != NULL && override[0] != '\0') {
        char *end = NULL;
        unsigned long value = strtoul(override, &end, 10);
        if (end != override && *end == '\0') {
            return (uint32_t)value;
        }
    }
#endif
    /* pkexec sets INVOKING_UID (and PKEXEC_UID on some implementations) for
     * the child it launches; prefer either over getuid() when present. */
    const char *candidates[] = { "INVOKING_UID", "PKEXEC_UID" };
    for (size_t i = 0; i < sizeof(candidates) / sizeof(candidates[0]); i++) {
        const char *value = getenv(candidates[i]);
        if (value != NULL && value[0] != '\0') {
            char *end = NULL;
            unsigned long parsed = strtoul(value, &end, 10);
            if (end != value && *end == '\0') {
                return (uint32_t)parsed;
            }
        }
    }
    return (uint32_t)getuid();
}

static int read_exact_request(struct mr_workingset_request *req)
{
    const unsigned char *cursor = (const unsigned char *)req;
    size_t total = sizeof(*req);
    size_t got = 0;
    while (got < total) {
        ssize_t n = read(STDIN_FILENO, (void *)(cursor + got), total - got);
        if (n == -1) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (n == 0) {
            return -1; /* EOF before a full request: refuse, never guess */
        }
        got += (size_t)n;
    }
    return 0;
}

static int write_exact_reply(const struct mr_workingset_reply *reply)
{
    const unsigned char *cursor = (const unsigned char *)reply;
    size_t total = sizeof(*reply);
    size_t sent = 0;
    while (sent < total) {
        ssize_t n = write(STDOUT_FILENO, cursor + sent, total - sent);
        if (n == -1) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        sent += (size_t)n;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 2 || strcmp(argv[1], "--request") != 0) {
        fputs("usage: memreduct-zamak-workingset-helper --request\n", stderr);
        return 2;
    }

    struct mr_workingset_request request;
    memset(&request, 0, sizeof(request));
    if (read_exact_request(&request) != 0) {
        fputs("could not read one full request struct from stdin\n", stderr);
        return 2;
    }

    struct mr_workingset_reply reply;
    memset(&reply, 0, sizeof(reply));
    uint32_t invoking_uid = invoking_uid_from_environment();

    /* Validate first: a request that fails validation must cause zero
     * syscalls beyond the failed read above, and run() re-validates anyway. */
    int status = mr_workingset_validate(&request, invoking_uid, &reply);
    if (status == MR_WS_OK) {
        status = mr_workingset_run(&request, invoking_uid, &reply);
    }

    if (write_exact_reply(&reply) != 0) {
        fputs("could not write the reply struct\n", stderr);
        return 1;
    }
    return status == MR_WS_OK ? 0 : 1;
}
