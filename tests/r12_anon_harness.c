/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * R12 experiment harness: runs the real mr_anon_reclaim_run() against one
 * already-created fixture scope and prints the result as one JSON line.
 * No test hook: the write goes to the scope's real memory.reclaim.
 *
 * Usage: r12_anon_harness <scope-dir> <budget> <batch> <max-batches>
 *        <swappiness> <psi-stop> <psi-rise> <min-ratio> <refault-limit>
 *        <swap-limit> <min-scope-anon> <pause-ms>
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "anon_reclaim.h"

int main(int argc, char **argv)
{
    if (argc != 13) {
        fprintf(stderr,
                "usage: %s <scope> <budget> <batch> <max> <swappiness> "
                "<psi-stop> <psi-rise> <min-ratio> <refault-limit> "
                "<swap-limit> <min-scope-anon> <pause-ms>\n",
                argv[0]);
        return 2;
    }
    struct mr_anon_config c;
    mr_anon_config_default(&c);
    c.budget_bytes = strtoull(argv[2], NULL, 10);
    c.batch_bytes = strtoull(argv[3], NULL, 10);
    c.max_batches = (uint32_t)strtoul(argv[4], NULL, 10);
    c.swappiness = atoi(argv[5]);
    c.psi_stop_centi = (uint32_t)strtoul(argv[6], NULL, 10);
    c.psi_rise_stop_centi = (uint32_t)strtoul(argv[7], NULL, 10);
    c.min_compression_ratio_centi = (uint32_t)strtoul(argv[8], NULL, 10);
    c.refault_limit_bytes = strtoull(argv[9], NULL, 10);
    c.swap_io_limit_pages_per_s = (uint32_t)strtoul(argv[10], NULL, 10);
    c.min_scope_anon_bytes = strtoull(argv[11], NULL, 10);
    c.batch_pause_ms = (uint32_t)strtoul(argv[12], NULL, 10);

    int fd = open(argv[1], O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) {
        perror("open scope");
        return 1;
    }
    struct mr_anon_result r;
    int rc = mr_anon_reclaim_run(fd, &c, &r);
    close(fd);
    if (rc != 0) {
        printf("{\"rc\":%d}\n", rc);
        return 0;
    }
    printf("{\"rc\":0,\"status\":%lld,\"status_name\":\"%s\",\"stop\":%lld,"
           "\"stop_name\":\"%s\",\"requested\":%llu,\"accepted\":%llu,"
           "\"attempted\":%u,\"acc_batches\":%u,\"rej_batches\":%u,"
           "\"error_code\":%d,\"anon_before\":%lld,\"anon_after\":%lld,"
           "\"file_before\":%lld,\"file_after\":%lld,"
           "\"inactive_anon_before\":%lld,\"inactive_anon_after\":%lld,"
           "\"zram_orig_before\":%lld,\"zram_orig_after\":%lld,"
           "\"zram_compr_before\":%lld,\"zram_compr_after\":%lld,"
           "\"zram_used_before\":%lld,\"zram_used_after\":%lld,"
           "\"mem_before\":%lld,\"mem_after\":%lld,"
           "\"psi_before\":%lld,\"psi_after\":%lld,\"psi_peak\":%lld,"
           "\"refault_delta\":%lld,\"swap_in\":%lld,\"swap_out\":%lld,"
           "\"swap_rate\":%lld,\"net_est\":%lld}\n",
           (long long)r.status, mr_anon_status_name(r.status),
           (long long)r.stop, mr_anon_stop_name(r.stop),
           (unsigned long long)r.requested_bytes,
           (unsigned long long)r.accepted_bytes,
           (unsigned)r.batches_attempted, (unsigned)r.batches_accepted,
           (unsigned)r.batches_rejected, (int)r.error_code,
           (long long)r.scope_anon_before, (long long)r.scope_anon_after,
           (long long)r.scope_file_before, (long long)r.scope_file_after,
           (long long)r.scope_inactive_anon_before,
           (long long)r.scope_inactive_anon_after,
           (long long)r.zram_orig_before, (long long)r.zram_orig_after,
           (long long)r.zram_compr_before, (long long)r.zram_compr_after,
           (long long)r.zram_used_before, (long long)r.zram_used_after,
           (long long)r.mem_available_before,
           (long long)r.mem_available_after,
           (long long)r.psi_before_centi, (long long)r.psi_after_centi,
           (long long)r.psi_peak_centi,
           (long long)r.refault_anon_delta_bytes,
           (long long)r.swap_in_pages, (long long)r.swap_out_pages,
           (long long)r.swap_out_pages_per_s,
           (long long)r.net_physical_estimate_bytes);
    return 0;
}
