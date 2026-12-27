/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12 experiment harness for the existing file-first engine: runs the real
 * mr_bal_reclaim_run() against one fixture scope and prints one JSON line.
 * This is the production-release baseline arm (swappiness=0, 32 MiB batches).
 *
 * Usage: r12_file_harness <scope-dir> <budget> <batch> <max-batches> <psi-stop>
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "balance_reclaim.h"

int main(int argc, char **argv)
{
    if (argc != 6) {
        fprintf(stderr,
                "usage: %s <scope> <budget> <batch> <max> <psi-stop>\n",
                argv[0]);
        return 2;
    }
    struct mr_bal_run_config cfg;
    mr_bal_run_config_for_budget(strtoull(argv[2], NULL, 10), &cfg);
    cfg.batch_bytes = strtoull(argv[3], NULL, 10);
    cfg.max_batches = (uint32_t)strtoul(argv[4], NULL, 10);
    cfg.psi_stop_centi = (uint32_t)strtoul(argv[5], NULL, 10);

    int fd = open(argv[1], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) {
        perror("open scope");
        return 1;
    }
    struct mr_bal_run_result r;
    int rc = mr_bal_reclaim_run(fd, &cfg, &r);
    close(fd);
    printf("{\"rc\":%d,\"status\":%lld,\"status_name\":\"%s\",\"stop\":%lld,"
           "\"stop_name\":\"%s\",\"requested\":%llu,\"accepted\":%llu,"
           "\"attempted\":%u,\"acc_batches\":%u,\"rej_batches\":%u,"
           "\"error_code\":%d}\n",
           rc, (long long)r.status, mr_bal_run_status_name(r.status),
           (long long)r.stop_reason, mr_bal_stop_name(r.stop_reason),
           (unsigned long long)r.requested_bytes,
           (unsigned long long)r.accepted_bytes, r.batches_attempted,
           r.batches_accepted, r.batches_rejected, (int)r.error_code);
    return 0;
}
