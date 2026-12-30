/* SPDX-License-Identifier: GPL-3.0-or-later
 * R17 product CLI: the same product_clean engine the GUI uses, plus a
 * read-only status view.  No root, no pkexec, no global drop_caches. */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "product_clean.h"
#include "balance_exec.h"
#include "zram_stats.h"

#define MIB (1024ull * 1024ull)
#define GIB (1024ull * MIB)

static int read_text(const char *path, char *buf, size_t cap)
{
    FILE *f = fopen(path, "re");
    if (f == NULL) return -1;
    size_t got = fread(buf, 1, cap - 1, f);
    int failed = ferror(f);
    (void)fclose(f);
    if (failed) return -1;
    buf[got] = '\0';
    return 0;
}

static int read_file_all(const char *path, char **out)
{
    if (path == NULL || out == NULL) return -1;
    *out = NULL;
    FILE *f = fopen(path, "re");
    if (f == NULL) return -1;
    if (fseek(f, 0, SEEK_END) != 0) {
        (void)fclose(f);
        return -2;
    }
    long end = ftell(f);
    if (end < 0 || fseek(f, 0, SEEK_SET) != 0) {
        (void)fclose(f);
        return -2;
    }
    size_t size = (size_t)end;
    if (size == SIZE_MAX) {
        (void)fclose(f);
        return -2;
    }
    char *buf = malloc(size + 1);
    if (buf == NULL) {
        (void)fclose(f);
        return -2;
    }
    size_t got = fread(buf, 1, size, f);
    int extra = fgetc(f);
    int failed = ferror(f);
    (void)fclose(f);
    if (got != size || extra != EOF || failed) {
        free(buf);
        return -2;
    }
    buf[size] = '\0';
    *out = buf;
    return 0;
}

static int64_t meminfo_kib(const char *text, const char *key)
{
    size_t n = strlen(key);
    for (const char *line = text; line != NULL && *line != '\0'; ) {
        if (strncmp(line, key, n) == 0 && line[n] == ':') {
            const char *p = line + n + 1;
            while (*p == ' ' || *p == '\t') p++;
            int64_t v = 0;
            int digits = 0;
            while (*p >= '0' && *p <= '9') { v = v * 10 + (*p - '0'); p++; digits++; }
            return digits > 0 ? v * 1024 : -1;
        }
        const char *nl = strchr(line, '\n');
        line = nl ? nl + 1 : NULL;
    }
    return -1;
}

static int64_t psi_some_centi(void)
{
    char text[1024];
    if (read_text("/proc/pressure/memory", text, sizeof text) != 0) return -1;
    const char *line = strstr(text, "some ");
    const char *p = line ? strstr(line, "avg10=") : NULL;
    if (p == NULL) return -1;
    double v = strtod(p + 6, NULL);
    return (v >= 0.0 && v <= 100.0) ? (int64_t)(v * 100.0 + 0.5) : -1;
}

static const char *scope_root(void)
{
    static char root[512];
    const char *session = mr_bal_exec_session_root();
    if (session != NULL && session[0] == '/')
        snprintf(root, sizeof root, "%s/app.slice", session);
    else {
        unsigned long uid = (unsigned long)getuid();
        snprintf(root, sizeof root,
                 "/sys/fs/cgroup/user.slice/user-%lu.slice/user@%lu.service/app.slice",
                 uid, uid);
    }
    return root;
}

struct scope_row {
    char rel[256];
    int64_t current, anon, file, inactive_file, inactive_anon, swapcached, local_psi;
};

static int read_scope_row(const char *root, const char *rel, struct scope_row *r)
{
    memset(r, 0, sizeof *r);
    r->current = r->anon = r->file = r->inactive_file = r->inactive_anon = -1;
    r->swapcached = -1;
    r->local_psi = -1;
    snprintf(r->rel, sizeof r->rel, "%s", rel);
    int fd = mr_bal_exec_open_scope_rel(root, rel);
    if (fd < 0) return -1;
    int stat_fd = openat(fd, "memory.stat", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (stat_fd >= 0) {
        char text[8192];
        ssize_t got = read(stat_fd, text, sizeof text - 1);
        (void)close(stat_fd);
        if (got > 0) {
            text[got] = '\0';
            for (char *line = text; *line != '\0'; ) {
                char key[64]; long long v = 0;
                if (sscanf(line, "%63s %lld", key, &v) == 2) {
                    if (strcmp(key, "anon") == 0) r->anon = v;
                    else if (strcmp(key, "file") == 0) r->file = v;
                    else if (strcmp(key, "inactive_file") == 0) r->inactive_file = v;
                    else if (strcmp(key, "inactive_anon") == 0) r->inactive_anon = v;
                    else if (strcmp(key, "swapcached") == 0) r->swapcached = v;
                }
                char *nl = strchr(line, '\n');
                line = nl ? nl + 1 : NULL;
            }
        }
    }
    int cur_fd = openat(fd, "memory.current", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (cur_fd >= 0) {
        char text[64]; ssize_t got = read(cur_fd, text, sizeof text - 1);
        (void)close(cur_fd);
        if (got > 0) { text[got] = '\0'; r->current = strtoll(text, NULL, 10); }
    }
    int psi_fd = openat(fd, "memory.pressure", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (psi_fd >= 0) {
        char text[512]; ssize_t got = read(psi_fd, text, sizeof text - 1);
        (void)close(psi_fd);
        if (got > 0) {
            text[got] = '\0';
            const char *line = strstr(text, "some ");
            const char *p = line ? strstr(line, "avg10=") : NULL;
            if (p != NULL) r->local_psi = (int64_t)(strtod(p + 6, NULL) * 100.0 + 0.5);
        }
    }
    (void)close(fd);
    return r->current >= 0 ? 0 : -1;
}

static void print_mib(int64_t bytes)
{
    if (bytes < 0) { printf("—"); return; }
    if (bytes >= (int64_t)GIB)
        printf("%.2f GiB", (double)bytes / (double)GIB);
    else
        printf("%.1f MiB", (double)bytes / (double)MIB);
}

static void print_signed_mib(int64_t bytes)
{
    if (bytes == -1 || bytes == INT64_MIN) { printf("—"); return; }
    if (bytes < 0) { printf("-"); print_mib(-bytes); return; }
    printf("+"); print_mib(bytes);
}

static void print_status(int json)
{
    char meminfo[16384];
    if (read_text("/proc/meminfo", meminfo, sizeof meminfo) != 0) {
        fprintf(stderr, "memreduct: cannot read /proc/meminfo\n");
        exit(1);
    }
    int64_t total = meminfo_kib(meminfo, "MemTotal");
    int64_t avail = meminfo_kib(meminfo, "MemAvailable");
    int64_t free_b = meminfo_kib(meminfo, "MemFree");
    int64_t cached = meminfo_kib(meminfo, "Cached");
    int64_t anon = meminfo_kib(meminfo, "AnonPages");
    int64_t swap_total = meminfo_kib(meminfo, "SwapTotal");
    int64_t swap_free = meminfo_kib(meminfo, "SwapFree");
    int64_t swap_cached = meminfo_kib(meminfo, "SwapCached");
    int64_t psi = psi_some_centi();
    struct mr_zram_pool pool;
    memset(&pool, 0, sizeof pool);
    (void)mr_zram_pool_read("/sys", "/proc/swaps", &pool);
    if (json) {
        printf("{\"mem_total_bytes\":%" PRId64 ",\"mem_available_bytes\":%" PRId64
               ",\"mem_free_bytes\":%" PRId64 ",\"cached_bytes\":%" PRId64
               ",\"anon_bytes\":%" PRId64 ",\"swap_total_bytes\":%" PRId64
               ",\"swap_free_bytes\":%" PRId64 ",\"swap_cached_bytes\":%" PRId64
               ",\"mem_used_bytes\":%" PRId64 ",\"psi_some_centi\":%" PRId64
               ",\"zram_healthy_devices\":%d,\"zram_unhealthy_devices\":%d"
               ",\"zram_healthy_room_anon_bytes\":%" PRId64
               ",\"zram_healthy_room_physical_bytes\":%" PRId64
               ",\"zram_healthy_room_logical_bytes\":%" PRId64
               ",\"zram_healthy_unlimited\":%d"
               ",\"zram_total_orig_bytes\":%" PRId64
               ",\"zram_total_compr_bytes\":%" PRId64
               ",\"zram_total_used_bytes\":%" PRId64
               ",\"disk_swap_used_bytes\":%" PRId64
               ",\"zram_devices\":[",
               total, avail, free_b, cached, anon, swap_total, swap_free,
               swap_cached, total - avail, psi,
               pool.healthy_count, pool.unhealthy_count, pool.healthy_room_anon,
               pool.healthy_room_physical, pool.healthy_room_logical,
               pool.healthy_unlimited,
               pool.total_orig, pool.total_compr, pool.total_used,
               pool.swap_disk_used_kb * 1024);
        for (int i = 0; i < pool.count; i++) {
            struct mr_zram_dev *d = &pool.dev[i];
            if (i) printf(",");
            printf("{\"name\":\"%s\",\"healthy\":%d,\"disksize\":%" PRId64
                   ",\"orig\":%" PRId64 ",\"compr\":%" PRId64
                   ",\"used\":%" PRId64 ",\"limit\":%" PRId64
                   ",\"failed_writes\":%" PRId64 ",\"priority\":%d,\"in_swaps\":%d}",
                   d->name, d->healthy, d->disksize, d->orig, d->compr, d->used,
                   d->limit, d->failed_writes, d->priority, d->in_swaps);
        }
        printf("]}\n");
        return;
    }
    printf("MemTotal:        "); print_mib(total); printf("\n");
    printf("MemAvailable:    "); print_mib(avail); printf("\n");
    printf("MemFree:         "); print_mib(free_b); printf("\n");
    printf("Cached:          "); print_mib(cached); printf("\n");
    printf("AnonPages:       "); print_mib(anon); printf("\n");
    printf("Swap:            used "); print_mib(swap_total - swap_free);
    printf(" / total "); print_mib(swap_total); printf("\n");
    if (psi >= 0) printf("PSI some avg10:  %" PRId64 ".%02" PRId64 "%%\n", psi / 100, psi % 100);
    else printf("PSI some avg10:  unavailable\n");
    printf("ZRAM pool:       %d healthy, %d unhealthy; healthy anon room (logical cap%s) ",
           pool.healthy_count, pool.unhealthy_count,
           pool.healthy_unlimited ? "; unlimited device, not a physical guarantee" : "");
    print_mib(pool.healthy_room_anon); printf("\n");
    for (int i = 0; i < pool.count; i++) {
        struct mr_zram_dev *d = &pool.dev[i];
        printf("  %-6s %-8s prio=%d disksize=", d->name,
               d->healthy ? "healthy" : "unhealthy", d->priority);
        print_mib(d->disksize);
        printf(" orig="); print_mib(d->orig);
        printf(" compr="); print_mib(d->compr);
        printf(" used="); print_mib(d->used);
        printf(" limit="); print_mib(d->limit);
        printf(" failed_writes=%" PRId64 "\n", d->failed_writes);
    }
    const char *root = scope_root();
    static char names[128 * 256];
    int64_t count = mr_bal_exec_list_scopes_tree(root, (uint32_t)getuid(), names, sizeof names);
    printf("Candidate scopes (%" PRId64 "):\n", count);
    for (int64_t i = 0; i < count; i++) {
        const char *rel = mr_bal_exec_tree_scope_name(i);
        struct scope_row r;
        if (rel == NULL || rel[0] == '\0' || read_scope_row(root, rel, &r) != 0) continue;
        printf("  %-70s current=", rel); print_mib(r.current);
        printf(" anon="); print_mib(r.anon);
        printf(" inactive_file="); print_mib(r.inactive_file);
        printf(" inactive_anon="); print_mib(r.inactive_anon);
        printf(" swapcached="); print_mib(r.swapcached);
        if (r.local_psi >= 0) printf(" psi=%" PRId64 ".%02" PRId64 "%%", r.local_psi / 100, r.local_psi % 100);
        printf("\n");
    }
}

static int parse_size(const char *s, uint64_t *out)
{
    if (s == NULL || out == NULL || s[0] == '\0') return -1;
    char *end = NULL;
    double v = strtod(s, &end);
    if (end == s || v < 0.0) return -1;
    while (*end == ' ') end++;
    double mult = 1.0;
    if (*end == 'k' || *end == 'K') { mult = 1024.0; end++; }
    else if (*end == 'm' || *end == 'M') { mult = 1024.0 * 1024.0; end++; }
    else if (*end == 'g' || *end == 'G') { mult = 1024.0 * 1024.0 * 1024.0; end++; }
    else if (*end == 't' || *end == 'T') { mult = 1024.0 * 1024.0 * 1024.0 * 1024.0; end++; }
    if (*end == 'i' || *end == 'I') end++;
    if (*end == 'b' || *end == 'B') end++;
    if (*end != '\0') return -1;
    *out = (uint64_t)(v * mult + 0.5);
    return 0;
}

static const char *state_dir(void)
{
    static char dir[512];
    const char *xdg = getenv("XDG_STATE_HOME");
    if (xdg != NULL && xdg[0] == '/') {
        snprintf(dir, sizeof dir, "%s/memreduct", xdg);
    } else {
        const char *home = getenv("HOME");
        if (home == NULL || home[0] != '/') return "";
        snprintf(dir, sizeof dir, "%s/.local/state/memreduct", home);
    }
    return dir;
}

static void mkdir_parents(const char *path)
{
    char tmp[512];
    snprintf(tmp, sizeof tmp, "%s", path);
    for (char *p = tmp + 1; *p != '\0'; p++) {
        if (*p == '/') {
            *p = '\0';
            (void)mkdir(tmp, 0700);
            *p = '/';
        }
    }
    (void)mkdir(tmp, 0700);
}

static const char *stop_reason_text(const char *stop)
{
    if (stop == NULL) return "unknown";
    if (strcmp(stop, "none") == 0) return "round finished within its budget";
    if (strcmp(stop, "target_met") == 0) return "the round reached its target";
    if (strcmp(stop, "refault") == 0) return "page refaults rose";
    if (strcmp(stop, "refault_high") == 0)
        return "recent anonymous page refaults exceeded the safety threshold";
    if (strcmp(stop, "refault_unknown") == 0)
        return "the recent anonymous refault counter was unreadable or reset";
    if (strcmp(stop, "no_anon") == 0) return "no reclaimable anonymous pages";
    if (strcmp(stop, "telemetry_missing") == 0)
        return "required telemetry was unreadable";
    if (strcmp(stop, "pressure_worse") == 0 ||
        strcmp(stop, "pressure_baseline") == 0 ||
        strcmp(stop, "pressure_peak") == 0 ||
        strcmp(stop, "psi_rose") == 0)
        return "memory pressure guard stopped the round";
    if (strcmp(stop, "swap_io") == 0 || strcmp(stop, "swapping") == 0)
        return "swap I/O guard stopped the round";
    if (strcmp(stop, "disk_swap_active") == 0)
        return "disk swap activity rose during the round";
    if (strcmp(stop, "zram_unhealthy") == 0)
        return "a ZRAM device became unhealthy";
    if (strcmp(stop, "zram_full") == 0) return "the ZRAM pool has no room left";
    if (strcmp(stop, "zram_ratio_low") == 0)
        return "the ZRAM compression ratio is too low";
    if (strcmp(stop, "cancelled") == 0) return "cancelled by the user";
    if (strcmp(stop, "no_target") == 0) return "no eligible application scope";
    if (strcmp(stop, "budget_spent") == 0) return "the round budget was spent";
    if (strcmp(stop, "error") == 0) return "execution error";
    return "other or unknown stop reason";
}

static void write_report(const struct mr_pc_result_v2 *r, const struct mr_pc_config *cfg,
                         const char *mode_name)
{
    const char *dir = state_dir();
    if (dir[0] == '\0') return;
    mkdir_parents(dir);
    char path[640];
    snprintf(path, sizeof path, "%s/last-clean.json", dir);
    FILE *f = fopen(path, "we");
    if (f == NULL) return;
    (void)fchmod(fileno(f), 0600);
    fprintf(f, "{\n");
    fprintf(f, "  \"schema\": 2,\n");
    fprintf(f, "  \"format\": \"memreduct-cli-last-clean\",\n");
    fprintf(f, "  \"timestamp_unix\": %lld,\n", (long long)time(NULL));
    fprintf(f, "  \"mode\": \"%s\",\n", mode_name);
    fprintf(f, "  \"anon_policy\": \"opt_in\",\n");
    fprintf(f, "  \"allow_anon\": %d,\n",
            cfg != NULL && cfg->allow_anon == 1 ? 1 : 0);
    fprintf(f, "  \"status\": %d,\n", r->status);
    fprintf(f, "  \"stop\": \"%s\",\n", r->stop);
    fprintf(f, "  \"stop_reason\": \"%s\",\n", stop_reason_text(r->stop));
    fprintf(f, "  \"execution_outcome_name\": \"%s\",\n", mr_pc_execution_outcome_name(r));
    fprintf(f, "  \"execution_outcome_code\": %d,\n", r->execution_outcome);
    fprintf(f, "  \"deprecated_fields\": [\"anon_net_estimate_bytes\", \"total_net_estimate_bytes\", \"outcome_name\"],\n");
    fprintf(f, "  \"scope_observation_valid\": %d,\n", r->scope_observation_valid);
    fprintf(f, "  \"scope_file_before_bytes\": %" PRId64 ",\n", r->scope_file_before_bytes);
    fprintf(f, "  \"scope_file_after_bytes\": %" PRId64 ",\n", r->scope_file_after_bytes);
    fprintf(f, "  \"scope_file_delta_bytes\": %" PRId64 ",\n", r->scope_file_delta_bytes);
    fprintf(f, "  \"scope_anon_before_bytes\": %" PRId64 ",\n", r->scope_anon_before_bytes);
    fprintf(f, "  \"scope_anon_after_bytes\": %" PRId64 ",\n", r->scope_anon_after_bytes);
    fprintf(f, "  \"scope_anon_delta_bytes\": %" PRId64 ",\n", r->scope_anon_delta_bytes);
    fprintf(f, "  \"scope_swap_before_bytes\": %" PRId64 ",\n", r->scope_swap_before_bytes);
    fprintf(f, "  \"scope_swap_after_bytes\": %" PRId64 ",\n", r->scope_swap_after_bytes);
    fprintf(f, "  \"scope_swap_delta_bytes\": %" PRId64 ",\n", r->scope_swap_delta_bytes);
    fprintf(f, "  \"scope_refault_file_pages\": %" PRId64 ",\n", r->scope_refault_file_pages);
    fprintf(f, "  \"scope_refault_anon_pages\": %" PRId64 ",\n", r->scope_refault_anon_pages);
    fprintf(f, "  \"scope_observation_source\": \"%s\",\n", r->scope_observation_source);
    fprintf(f, "  \"scope_observation_window\": \"%s\",\n", r->scope_observation_window);
    fprintf(f, "  \"host_observation_valid\": %d,\n", r->host_observation_valid);
    fprintf(f, "  \"host_mem_available_before\": %" PRId64 ",\n", r->mem_available_before);
    fprintf(f, "  \"host_mem_available_after\": %" PRId64 ",\n", r->mem_available_after);
    fprintf(f, "  \"host_mem_available_delta\": %" PRId64 ",\n", r->mem_available_delta);
    fprintf(f, "  \"host_mem_free_before\": %" PRId64 ",\n", r->mem_free_before);
    fprintf(f, "  \"host_mem_free_after\": %" PRId64 ",\n", r->mem_free_after);
    fprintf(f, "  \"host_mem_free_delta\": %" PRId64 ",\n", r->host_mem_free_delta);
    fprintf(f, "  \"host_swap_cached_before\": %" PRId64 ",\n", r->swap_cached_before);
    fprintf(f, "  \"host_swap_cached_after\": %" PRId64 ",\n", r->swap_cached_after);
    fprintf(f, "  \"host_swap_cached_delta\": %" PRId64 ",\n", r->swap_cached_delta);
    fprintf(f, "  \"host_psi_before_centi\": %" PRId64 ",\n", r->psi_before_centi);
    fprintf(f, "  \"host_psi_after_centi\": %" PRId64 ",\n", r->psi_after_centi);
    fprintf(f, "  \"host_psi_peak_centi\": %" PRId64 ",\n", r->psi_peak_centi);
    fprintf(f, "  \"host_swap_in_pages\": %" PRId64 ",\n", r->swap_in_pages);
    fprintf(f, "  \"host_swap_out_pages\": %" PRId64 ",\n", r->swap_out_pages);
    fprintf(f, "  \"host_refault_anon_pages\": %" PRId64 ",\n", r->refault_anon_pages);
    fprintf(f, "  \"host_refault_file_pages\": %" PRId64 ",\n", r->refault_file_pages);
    fprintf(f, "  \"host_settled_30s_delta\": %" PRId64 ",\n", r->settled_30s_delta);
    fprintf(f, "  \"host_settled_60s_delta\": %" PRId64 ",\n", r->settled_60s_delta);
    fprintf(f, "  \"host_settled_300s_delta\": %" PRId64 ",\n", r->settled_300s_delta);
    fprintf(f, "  \"host_observation_source\": \"%s\",\n", r->host_observation_source);
    fprintf(f, "  \"host_observation_window\": \"%s\",\n", r->host_observation_window);
    fprintf(f, "  \"host_counter_window\": \"%s\",\n", r->host_counter_window);
    fprintf(f, "  \"host_counter_samples\": %d,\n", r->host_counter_samples);
    fprintf(f, "  \"causal_attribution_possible\": %d,\n", r->causal_attribution_possible);
    fprintf(f, "  \"zram_device_count\": %d,\n", r->zram_device_count);
    {
        char zdev[32768];
        if (mr_ra_zram_devices_json(r->zram_devices, r->zram_device_count,
                                    zdev, sizeof zdev) == 0)
            fprintf(f, "  \"zram_devices\": %s,\n", zdev);
        else
            fprintf(f, "  \"zram_devices\": [],\n");
    }
    {
        static char batch_json[MR_PC_JSON_CAP];
        if (mr_pc_batches_json(batch_json, sizeof batch_json) != 0)
            snprintf(batch_json, sizeof batch_json, "null");
        fprintf(f, "  \"batch_count\": %d,\n", mr_pc_batch_count());
        fprintf(f, "  \"batch_records\": %s,\n", batch_json);
        static char cand_json[MR_PC_JSON_CAP];
        if (mr_pc_candidates_json(cand_json, sizeof cand_json) != 0)
            snprintf(cand_json, sizeof cand_json, "null");
        fprintf(f, "  \"candidate_count\": %d,\n", mr_pc_candidate_count());
        fprintf(f, "  \"candidate_audit\": %s,\n", cand_json);
        fprintf(f, "  \"kernel_release\": \"%s\",\n", mr_pc_kernel_release());
        fprintf(f, "  \"cgroup_v2_capable\": %d,\n", mr_pc_cgroup_v2_capable());
    }
    fprintf(f, "  \"target_bytes\": %" PRIu64 ",\n", r->target_bytes);
    fprintf(f, "  \"target_met\": %d,\n", r->target_met);
    fprintf(f, "  \"requested_bytes\": %" PRIu64 ",\n", r->requested_bytes);
    fprintf(f, "  \"accepted_bytes\": %" PRIu64 ",\n", r->accepted_bytes);
    fprintf(f, "  \"observed_file_bytes\": %" PRIu64 ",\n", r->observed_file_bytes);
    fprintf(f, "  \"observed_anon_bytes\": %" PRIu64 ",\n", r->observed_anon_bytes);
    fprintf(f, "  \"batches\": %" PRIu64 ",\n", r->batches);
    fprintf(f, "  \"scopes_scanned\": %" PRIu64 ",\n", r->scopes_scanned);
    fprintf(f, "  \"scopes_used\": %" PRIu64 ",\n", r->scopes_used);
    fprintf(f, "  \"file_scopes_used\": %" PRIu64 ",\n", r->file_scopes_used);
    fprintf(f, "  \"anon_scopes_used\": %" PRIu64 ",\n", r->anon_scopes_used);
    fprintf(f, "  \"mem_total_before\": %" PRId64 ",\n", r->mem_total_before);
    fprintf(f, "  \"mem_available_before\": %" PRId64 ",\n", r->mem_available_before);
    fprintf(f, "  \"mem_available_after\": %" PRId64 ",\n", r->mem_available_after);
    fprintf(f, "  \"mem_available_peak\": %" PRId64 ",\n", r->mem_available_peak);
    fprintf(f, "  \"mem_available_delta\": %" PRId64 ",\n", r->mem_available_delta);
    fprintf(f, "  \"mem_available_peak_delta\": %" PRId64 ",\n", r->mem_available_peak_delta);
    fprintf(f, "  \"mem_available_settled\": %" PRId64 ",\n", r->mem_available_settled);
    fprintf(f, "  \"mem_available_settled_delta\": %" PRId64 ",\n", r->mem_available_settled_delta);
    fprintf(f, "  \"settled_30s_delta\": %" PRId64 ",\n", r->settled_30s_delta);
    fprintf(f, "  \"settled_60s_delta\": %" PRId64 ",\n", r->settled_60s_delta);
    fprintf(f, "  \"settled_300s_delta\": %" PRId64 ",\n", r->settled_300s_delta);
    fprintf(f, "  \"zram_orig_before\": %" PRId64 ",\n", r->zram_orig_before);
    fprintf(f, "  \"zram_compr_before\": %" PRId64 ",\n", r->zram_compr_before);
    fprintf(f, "  \"zram_used_before\": %" PRId64 ",\n", r->zram_used_before);
    fprintf(f, "  \"zram_orig_after\": %" PRId64 ",\n", r->zram_orig_after);
    fprintf(f, "  \"zram_compr_after\": %" PRId64 ",\n", r->zram_compr_after);
    fprintf(f, "  \"zram_used_after\": %" PRId64 ",\n", r->zram_used_after);
    fprintf(f, "  \"zram_orig_delta\": %" PRId64 ",\n", r->zram_orig_delta);
    fprintf(f, "  \"zram_compr_delta\": %" PRId64 ",\n", r->zram_compr_delta);
    fprintf(f, "  \"zram_used_delta\": %" PRId64 ",\n", r->zram_used_delta);
    fprintf(f, "  \"disk_swap_used_before\": %" PRId64 ",\n", r->disk_swap_used_before);
    fprintf(f, "  \"disk_swap_used_after\": %" PRId64 ",\n", r->disk_swap_used_after);
    fprintf(f, "  \"disk_swap_used_delta\": %" PRId64 ",\n", r->disk_swap_used_delta);
    fprintf(f, "  \"psi_before_centi\": %" PRId64 ",\n", r->psi_before_centi);
    fprintf(f, "  \"psi_after_centi\": %" PRId64 ",\n", r->psi_after_centi);
    fprintf(f, "  \"psi_peak_centi\": %" PRId64 ",\n", r->psi_peak_centi);
    fprintf(f, "  \"swap_in_pages\": %" PRId64 ",\n", r->swap_in_pages);
    fprintf(f, "  \"swap_out_pages\": %" PRId64 ",\n", r->swap_out_pages);
    fprintf(f, "  \"refault_anon_pages\": %" PRId64 ",\n", r->refault_anon_pages);
    fprintf(f, "  \"refault_file_pages\": %" PRId64 ",\n", r->refault_file_pages);
    fprintf(f, "  \"duration_ms\": %" PRId64 ",\n", r->duration_ms);
    fprintf(f, "  \"settle_ms_observed\": %" PRId64 ",\n", r->settle_ms_observed);
    fprintf(f, "  \"zram_room_anon_bytes\": %" PRId64 ",\n", r->zram_room_anon_bytes);
    fprintf(f, "  \"zram_ratio_centi\": %" PRId64 ",\n", r->zram_ratio_centi);
    fprintf(f, "  \"zram_healthy_devices\": %d,\n", r->zram_healthy_devices);
    fprintf(f, "  \"zram_unhealthy_devices\": %d,\n", r->zram_unhealthy_devices);
    fprintf(f, "  \"self_cgroup_skipped\": %" PRId64 ",\n", r->self_cgroup_skipped);
    fprintf(f, "  \"protected_scopes_skipped\": %" PRId64 ",\n", r->protected_scopes_skipped);
    fprintf(f, "  \"anon_net_estimate_bytes\": %" PRId64 ",\n", r->anon_net_estimate_bytes);
    fprintf(f, "  \"total_net_estimate_bytes\": %" PRId64 ",\n", r->total_net_estimate_bytes);
    fprintf(f, "  \"target_kind\": \"%s\",\n", mr_pc_target_kind_name(r->target_kind));
    fprintf(f, "  \"telemetry_valid\": %d,\n", r->telemetry_valid);
    fprintf(f, "  \"mem_used_before\": %" PRId64 ",\n", r->mem_used_before);
    fprintf(f, "  \"mem_used_after\": %" PRId64 ",\n", r->mem_used_after);
    fprintf(f, "  \"mem_used_settled\": %" PRId64 ",\n", r->mem_used_settled);
    fprintf(f, "  \"mem_used_30s\": %" PRId64 ",\n", r->mem_used_30s);
    fprintf(f, "  \"mem_used_60s\": %" PRId64 ",\n", r->mem_used_60s);
    fprintf(f, "  \"mem_used_300s\": %" PRId64 ",\n", r->mem_used_300s);
    fprintf(f, "  \"target_gap_before\": %" PRId64 ",\n", r->target_gap_before);
    fprintf(f, "  \"target_gap_after\": %" PRId64 ",\n", r->target_gap_after);
    fprintf(f, "  \"partial_observed_bytes\": %" PRIu64 ",\n", r->partial_observed_bytes);
    fprintf(f, "  \"swap_cached_before\": %" PRId64 ",\n", r->swap_cached_before);
    fprintf(f, "  \"swap_cached_after\": %" PRId64 ",\n", r->swap_cached_after);
    fprintf(f, "  \"swap_cached_delta\": %" PRId64 ",\n", r->swap_cached_delta);
    fprintf(f, "  \"scope_swapcached_before\": %" PRId64 ",\n", r->scope_swapcached_before);
    fprintf(f, "  \"scope_swapcached_after\": %" PRId64 ",\n", r->scope_swapcached_after);
    fprintf(f, "  \"zram_room_physical_bytes\": %" PRId64 ",\n", r->zram_room_physical_bytes);
    fprintf(f, "  \"zram_room_logical_bytes\": %" PRId64 ",\n", r->zram_room_logical_bytes);
    fprintf(f, "  \"zram_unlimited\": %d,\n", r->zram_unlimited);
    fprintf(f, "  \"zram_swap_used_before\": %" PRId64 ",\n", r->zram_swap_used_before);
    fprintf(f, "  \"zram_swap_used_after\": %" PRId64 ",\n", r->zram_swap_used_after);
    fprintf(f, "  \"zram_swap_used_delta\": %" PRId64 ",\n", r->zram_swap_used_delta);
    fprintf(f, "  \"dynamic_budget_bytes\": %" PRId64 ",\n", r->dynamic_budget_bytes);
    fprintf(f, "  \"candidate_file_bytes\": %" PRId64 ",\n", r->candidate_file_bytes);
    fprintf(f, "  \"candidate_anon_bytes\": %" PRId64 ",\n", r->candidate_anon_bytes);
    fprintf(f, "  \"protected_foreground_scopes\": %" PRId64 ",\n", r->protected_foreground_scopes);
    fprintf(f, "  \"protected_user_scopes\": %" PRId64 ",\n", r->protected_user_scopes);
    fprintf(f, "  \"protected_desktop_scopes\": %" PRId64 ",\n", r->protected_desktop_scopes);
    fprintf(f, "  \"protected_writing_scopes\": %" PRId64 ",\n", r->protected_writing_scopes);
    fprintf(f, "  \"protected_unknown_scopes\": %" PRId64 ",\n", r->protected_unknown_scopes);
    fprintf(f, "  \"batches_rejected\": %" PRId64 ",\n", r->batches_rejected);
    fprintf(f, "  \"settle_requested_ms\": %" PRIu64 "\n", cfg->settle_ms);
    fprintf(f, "}\n");
    (void)fclose(f);
}

static void print_result(const struct mr_pc_result_v2 *r, int json,
                         int allow_anon)
{
    if (json) {
        char zdev[32768];
        if (mr_ra_zram_devices_json(r->zram_devices, r->zram_device_count,
                                    zdev, sizeof zdev) != 0)
            snprintf(zdev, sizeof zdev, "[]");
        static char batch_json[MR_PC_JSON_CAP];
        if (mr_pc_batches_json(batch_json, sizeof batch_json) != 0)
            snprintf(batch_json, sizeof batch_json, "null");
        static char cand_json[MR_PC_JSON_CAP];
        if (mr_pc_candidates_json(cand_json, sizeof cand_json) != 0)
            snprintf(cand_json, sizeof cand_json, "null");
        printf("{\"schema\":2,\"format\":\"memreduct-cli-result\",\"status\":%d,\"stop\":\"%s\",\"target_met\":%d"
               ",\"execution_outcome_name\":\"%s\",\"execution_outcome_code\":%d"
               ",\"stop_reason\":\"%s\",\"anon_policy\":\"opt_in\",\"allow_anon\":%d"
               ",\"deprecated_fields\":[\"anon_net_estimate_bytes\",\"total_net_estimate_bytes\",\"outcome_name\"]"
               ",\"requested_bytes\":%" PRIu64 ",\"accepted_bytes\":%" PRIu64
               ",\"observed_file_bytes\":%" PRIu64 ",\"observed_anon_bytes\":%" PRIu64
               ",\"batches\":%" PRIu64 ",\"scopes_scanned\":%" PRIu64
               ",\"scopes_used\":%" PRIu64 ",\"mem_available_before\":%" PRId64
               ",\"mem_available_after\":%" PRId64 ",\"mem_available_delta\":%" PRId64
               ",\"mem_available_peak_delta\":%" PRId64
               ",\"mem_available_settled_delta\":%" PRId64
               ",\"settled_30s_delta\":%" PRId64 ",\"settled_60s_delta\":%" PRId64
               ",\"settled_300s_delta\":%" PRId64
               ",\"zram_orig_delta\":%" PRId64 ",\"zram_compr_delta\":%" PRId64
               ",\"zram_used_delta\":%" PRId64 ",\"disk_swap_used_delta\":%" PRId64
               ",\"psi_before_centi\":%" PRId64 ",\"psi_after_centi\":%" PRId64
               ",\"psi_peak_centi\":%" PRId64 ",\"swap_in_pages\":%" PRId64
               ",\"swap_out_pages\":%" PRId64 ",\"refault_anon_pages\":%" PRId64
               ",\"refault_file_pages\":%" PRId64 ",\"duration_ms\":%" PRId64
               ",\"zram_healthy_devices\":%d,\"zram_unhealthy_devices\":%d"
               ",\"anon_net_estimate_bytes\":%" PRId64
               ",\"total_net_estimate_bytes\":%" PRId64
               ",\"target_kind\":\"%s\",\"target_bytes\":%llu"
               ",\"telemetry_valid\":%d"
               ",\"mem_used_before\":%" PRId64 ",\"mem_used_after\":%" PRId64
               ",\"mem_used_settled\":%" PRId64
               ",\"target_gap_before\":%" PRId64 ",\"target_gap_after\":%" PRId64
               ",\"partial_observed_bytes\":%" PRIu64
               ",\"swap_cached_before\":%" PRId64 ",\"swap_cached_after\":%" PRId64
               ",\"swap_cached_delta\":%" PRId64
               ",\"scope_swapcached_before\":%" PRId64
               ",\"scope_swapcached_after\":%" PRId64
               ",\"zram_room_physical_bytes\":%" PRId64
               ",\"zram_room_logical_bytes\":%" PRId64
               ",\"zram_unlimited\":%d"
               ",\"zram_swap_used_before\":%" PRId64
               ",\"zram_swap_used_after\":%" PRId64
               ",\"zram_swap_used_delta\":%" PRId64
               ",\"dynamic_budget_bytes\":%" PRId64
               ",\"candidate_file_bytes\":%" PRId64
               ",\"candidate_anon_bytes\":%" PRId64
               ",\"protected_foreground_scopes\":%" PRId64
               ",\"protected_user_scopes\":%" PRId64
               ",\"protected_desktop_scopes\":%" PRId64
               ",\"protected_writing_scopes\":%" PRId64
               ",\"protected_unknown_scopes\":%" PRId64
               ",\"batches_rejected\":%" PRId64,
               r->status, r->stop, r->target_met, mr_pc_execution_outcome_name(r),
               r->execution_outcome, stop_reason_text(r->stop), allow_anon,
               r->requested_bytes, r->accepted_bytes,
               r->observed_file_bytes, r->observed_anon_bytes, r->batches,
               r->scopes_scanned, r->scopes_used, r->mem_available_before,
               r->mem_available_after, r->mem_available_delta,
               r->mem_available_peak_delta, r->mem_available_settled_delta,
               r->settled_30s_delta, r->settled_60s_delta, r->settled_300s_delta,
               r->zram_orig_delta, r->zram_compr_delta, r->zram_used_delta,
               r->disk_swap_used_delta, r->psi_before_centi, r->psi_after_centi,
               r->psi_peak_centi, r->swap_in_pages, r->swap_out_pages,
               r->refault_anon_pages, r->refault_file_pages, r->duration_ms,
               r->zram_healthy_devices, r->zram_unhealthy_devices,
               r->anon_net_estimate_bytes, r->total_net_estimate_bytes,
               mr_pc_target_kind_name(r->target_kind),
               (unsigned long long)r->target_bytes, r->telemetry_valid,
               r->mem_used_before, r->mem_used_after, r->mem_used_settled,
               r->target_gap_before, r->target_gap_after,
               r->partial_observed_bytes, r->swap_cached_before,
               r->swap_cached_after, r->swap_cached_delta,
               r->scope_swapcached_before, r->scope_swapcached_after,
               r->zram_room_physical_bytes, r->zram_room_logical_bytes,
               r->zram_unlimited, r->zram_swap_used_before,
               r->zram_swap_used_after, r->zram_swap_used_delta,
               r->dynamic_budget_bytes, r->candidate_file_bytes,
               r->candidate_anon_bytes, r->protected_foreground_scopes,
               r->protected_user_scopes, r->protected_desktop_scopes,
               r->protected_writing_scopes, r->protected_unknown_scopes,
               r->batches_rejected);
        printf(",\"scope_observation_valid\":%d"
               ",\"scope_file_before_bytes\":%" PRId64
               ",\"scope_file_after_bytes\":%" PRId64
               ",\"scope_file_delta_bytes\":%" PRId64
               ",\"scope_anon_before_bytes\":%" PRId64
               ",\"scope_anon_after_bytes\":%" PRId64
               ",\"scope_anon_delta_bytes\":%" PRId64
               ",\"scope_swap_before_bytes\":%" PRId64
               ",\"scope_swap_after_bytes\":%" PRId64
               ",\"scope_swap_delta_bytes\":%" PRId64
               ",\"scope_refault_file_pages\":%" PRId64
               ",\"scope_refault_anon_pages\":%" PRId64
               ",\"scope_observation_source\":\"%s\""
               ",\"scope_observation_window\":\"%s\"",
               r->scope_observation_valid, r->scope_file_before_bytes,
               r->scope_file_after_bytes, r->scope_file_delta_bytes,
               r->scope_anon_before_bytes, r->scope_anon_after_bytes,
               r->scope_anon_delta_bytes, r->scope_swap_before_bytes,
               r->scope_swap_after_bytes, r->scope_swap_delta_bytes,
               r->scope_refault_file_pages, r->scope_refault_anon_pages,
               r->scope_observation_source, r->scope_observation_window);
        printf(",\"host_observation_valid\":%d"
               ",\"host_mem_available_before\":%" PRId64
               ",\"host_mem_available_after\":%" PRId64
               ",\"host_mem_available_delta\":%" PRId64
               ",\"host_mem_free_before\":%" PRId64
               ",\"host_mem_free_after\":%" PRId64
               ",\"host_mem_free_delta\":%" PRId64
               ",\"host_swap_cached_before\":%" PRId64
               ",\"host_swap_cached_after\":%" PRId64
               ",\"host_swap_cached_delta\":%" PRId64
               ",\"host_psi_before_centi\":%" PRId64
               ",\"host_psi_after_centi\":%" PRId64
               ",\"host_psi_peak_centi\":%" PRId64
               ",\"host_swap_in_pages\":%" PRId64
               ",\"host_swap_out_pages\":%" PRId64
               ",\"host_refault_anon_pages\":%" PRId64
               ",\"host_refault_file_pages\":%" PRId64
               ",\"host_settled_30s_delta\":%" PRId64
               ",\"host_settled_60s_delta\":%" PRId64
               ",\"host_settled_300s_delta\":%" PRId64
               ",\"host_observation_source\":\"%s\""
               ",\"host_observation_window\":\"%s\""
               ",\"host_counter_window\":\"%s\""
               ",\"host_counter_samples\":%d"
               ",\"causal_attribution_possible\":%d"
               ",\"zram_device_count\":%d,\"zram_devices\":%s"
               ",\"batch_count\":%d,\"batch_records\":%s"
               ",\"candidate_count\":%d,\"candidate_audit\":%s"
               ",\"kernel_release\":\"%s\",\"cgroup_v2_capable\":%d}\n",
               r->host_observation_valid, r->mem_available_before,
               r->mem_available_after, r->mem_available_delta,
               r->mem_free_before, r->mem_free_after,
               r->host_mem_free_delta, r->swap_cached_before,
               r->swap_cached_after, r->swap_cached_delta,
               r->psi_before_centi, r->psi_after_centi,
               r->psi_peak_centi, r->swap_in_pages, r->swap_out_pages,
               r->refault_anon_pages, r->refault_file_pages,
               r->settled_30s_delta, r->settled_60s_delta,
               r->settled_300s_delta,
               r->host_observation_source, r->host_observation_window,
               r->host_counter_window, r->host_counter_samples,
               r->causal_attribution_possible, r->zram_device_count, zdev,
               mr_pc_batch_count(), batch_json,
               mr_pc_candidate_count(), cand_json,
               mr_pc_kernel_release(), mr_pc_cgroup_v2_capable());
        return;
    }
    printf("status: %d  stop: %s  execution outcome: %s  target_met: %s\n", r->status,
           r->stop, mr_pc_execution_outcome_name(r), r->target_met ? "yes" : "no");
    printf("stop reason: %s\n", stop_reason_text(r->stop));
    printf("anon policy: opt-in (enabled=%s)\n", allow_anon ? "yes" : "no");
    printf("target: %s  target bytes: ", mr_pc_target_kind_name(r->target_kind));
    print_mib((int64_t)r->target_bytes);
    printf("  before/after used: ");
    print_mib(r->mem_used_before); printf(" -> "); print_mib(r->mem_used_after);
    printf("  gap before/after: "); print_mib(r->target_gap_before);
    printf(" -> "); print_mib(r->target_gap_after); printf("\n");
    printf("telemetry mask: 0x%x  dynamic budget: ", r->telemetry_valid);
    print_mib(r->dynamic_budget_bytes);
    printf("  candidates file/anon: "); print_mib(r->candidate_file_bytes);
    printf(" / "); print_mib(r->candidate_anon_bytes); printf("\n");
    printf("protected scopes: foreground=%" PRId64 " user=%" PRId64 " desktop=%" PRId64
           " writing=%" PRId64 " unknown=%" PRId64 "  batches rejected=%" PRId64 "\n",
           r->protected_foreground_scopes, r->protected_user_scopes,
           r->protected_desktop_scopes, r->protected_writing_scopes,
           r->protected_unknown_scopes, r->batches_rejected);
    printf("batches: %" PRIu64 "  scopes scanned/used: %" PRIu64 "/%" PRIu64 "\n",
           r->batches, r->scopes_scanned, r->scopes_used);
    printf("requested: "); print_mib((int64_t)r->requested_bytes);
    printf("  accepted: "); print_mib((int64_t)r->accepted_bytes);
    printf("  observed file: "); print_mib((int64_t)r->observed_file_bytes);
    printf("  observed anon: "); print_mib((int64_t)r->observed_anon_bytes);
    printf("  partial observed: "); print_mib((int64_t)r->partial_observed_bytes); printf("\n");
    printf("scope observation (valid=%d; %s; %s; not causal): file ",
           r->scope_observation_valid, r->scope_observation_window,
           r->scope_observation_source);
    print_mib(r->scope_file_before_bytes); printf(" -> "); print_mib(r->scope_file_after_bytes);
    printf(" (delta "); print_signed_mib(r->scope_file_delta_bytes); printf(")  anon ");
    print_mib(r->scope_anon_before_bytes); printf(" -> "); print_mib(r->scope_anon_after_bytes);
    printf(" (delta "); print_signed_mib(r->scope_anon_delta_bytes); printf(")\n");
    printf("scope swap "); print_mib(r->scope_swap_before_bytes); printf(" -> ");
    print_mib(r->scope_swap_after_bytes); printf(" (delta ");
    print_signed_mib(r->scope_swap_delta_bytes);
    printf(")  refault file/anon pages: %" PRId64 " / %" PRId64 "\n",
           r->scope_refault_file_pages, r->scope_refault_anon_pages);
    printf("host observation (valid=%d; %s; %s; concurrent, causality unknown):\n",
           r->host_observation_valid, r->host_observation_window,
           r->host_observation_source);
    printf("MemAvailable before/after: "); print_mib(r->mem_available_before);
    printf(" -> "); print_mib(r->mem_available_after);
    printf("  immediate delta: "); print_signed_mib(r->mem_available_delta);
    printf("  max observed delta: "); print_signed_mib(r->mem_available_peak_delta); printf("\n");
    printf("MemFree before/after: "); print_mib(r->mem_free_before);
    printf(" -> "); print_mib(r->mem_free_after);
    printf("  delta: "); print_signed_mib(r->host_mem_free_delta); printf("\n");
    printf("settled +30s: "); print_signed_mib(r->settled_30s_delta);
    printf("  +60s: "); print_signed_mib(r->settled_60s_delta);
    printf("  +300s: "); print_signed_mib(r->settled_300s_delta);
    printf("  final: "); print_signed_mib(r->mem_available_settled_delta); printf("\n");
    printf("host ZRAM aggregate orig/compr/used delta (concurrent; not attributed): ");
    print_signed_mib(r->zram_orig_delta);
    printf(" / "); print_signed_mib(r->zram_compr_delta);
    printf(" / "); print_signed_mib(r->zram_used_delta);
    printf("  disk swap delta: "); print_signed_mib(r->disk_swap_used_delta); printf("\n");
    if (r->psi_before_centi >= 0 && r->psi_after_centi >= 0 && r->psi_peak_centi >= 0) {
        printf("PSI before/after/peak: %" PRId64 ".%02" PRId64 "%% / %" PRId64 ".%02" PRId64 "%% / %" PRId64 ".%02" PRId64 "%%\n",
               r->psi_before_centi / 100, r->psi_before_centi % 100,
               r->psi_after_centi / 100, r->psi_after_centi % 100,
               r->psi_peak_centi / 100, r->psi_peak_centi % 100);
    } else {
        printf("PSI before/after/peak: unavailable\n");
    }
    printf("swap in/out pages: %" PRId64 " / %" PRId64 "  refault anon/file: %" PRId64 " / %" PRId64 "\n",
           r->swap_in_pages, r->swap_out_pages, r->refault_anon_pages, r->refault_file_pages);
    printf("ZRAM devices healthy/unhealthy: %d / %d  room anon: ",
           r->zram_healthy_devices, r->zram_unhealthy_devices);
    print_mib(r->zram_room_anon_bytes);
    printf("  room physical/logical: "); print_mib(r->zram_room_physical_bytes);
    printf(" / "); print_mib(r->zram_room_logical_bytes);
    printf("  unlimited=%d\n", r->zram_unlimited);
    printf("ZRAM swap used before/after/delta: "); print_mib(r->zram_swap_used_before);
    printf(" -> "); print_mib(r->zram_swap_used_after);
    printf("  delta: "); print_signed_mib(r->zram_swap_used_delta); printf("\n");
    printf("SwapCached before/after/delta: "); print_mib(r->swap_cached_before);
    printf(" -> "); print_mib(r->swap_cached_after);
    printf("  delta: "); print_signed_mib(r->swap_cached_delta);
    printf("  scope swapcached before/after: "); print_mib(r->scope_swapcached_before);
    printf(" -> "); print_mib(r->scope_swapcached_after); printf("\n");
    {
        char ztext[32768];
        if (mr_ra_zram_devices_text(r->zram_devices, r->zram_device_count,
                                    ztext, sizeof ztext) != 0)
            snprintf(ztext, sizeof ztext, "none");
        printf("ZRAM devices (per-device; physical cost not summed): %s\n", ztext);
    }
    printf("causal attribution possible: %d (host observation is concurrent)\n",
           r->causal_attribution_possible);
    {
        static char cand_text[MR_PC_JSON_CAP];
        if (mr_pc_candidate_count() > 0 &&
            mr_pc_candidates_text(cand_text, sizeof cand_text) == 0)
            printf("candidate audit: %s\n", cand_text);
    }
    printf("duration: %" PRId64 " ms\n", r->duration_ms);
}

static void usage(void)
{
    fprintf(stderr,
        "Usage: memreduct-cli [--status] [--clean] [--report] [--json]\n"
        "       [--mode quick|smart|deep] [--target SIZE] [--target-used SIZE]\n"
        "       [--target-available SIZE] [--settle SECONDS]\n"
        "       [--scope REL]... [--max-request SIZE] [--max-batches N]\n"
        "       [--allow-anon] [--no-anon]\n"
        "  --status   read-only machine, ZRAM and candidate scope status\n"
        "  --clean    run the unified product clean engine (default mode smart)\n"
        "  --report   print the last clean JSON report, or status if none\n"
        "  --target   legacy MemAvailable target (e.g. 8G, 9G); 0 = mode default\n"
        "  --target-used SIZE       target for used memory (MemTotal - MemAvailable)\n"
        "  --target-available SIZE  target for MemAvailable (same as --target)\n"
        "  --max-request SIZE       override the dynamic per-round budget (0 = auto)\n"
        "  --max-batches N          override the per-round batch cap (0 = auto)\n"
        "  --allow-anon             explicitly opt in to bounded anonymous-page reclaim\n"
        "  --no-anon                keep anonymous-page reclaim off (default)\n"
        "  --settle   synchronous observation window in seconds (30/60/300)\n"
        "  --scope    restrict the round to this relative scope path (repeatable)\n");
}

int main(int argc, char **argv)
{
    int do_status = 0, do_clean = 0, do_report = 0, json = 0;
    int mode = MR_PC_SMART;
    uint64_t target = 0;
    int target_kind = MR_PC_TARGET_NONE;
    uint64_t settle_ms = 0;
    uint64_t max_request = 0;
    uint32_t max_batches = 0;
    int allow_anon = 0;
    int no_anon = 0;
    const char *scopes[64];
    int scope_count = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (strcmp(a, "--status") == 0) do_status = 1;
        else if (strcmp(a, "--clean") == 0) do_clean = 1;
        else if (strcmp(a, "--report") == 0) do_report = 1;
        else if (strcmp(a, "--json") == 0) json = 1;
        else if (strcmp(a, "--mode") == 0 && i + 1 < argc) {
            const char *m = argv[++i];
            if (strcmp(m, "quick") == 0) mode = MR_PC_QUICK;
            else if (strcmp(m, "smart") == 0) mode = MR_PC_SMART;
            else if (strcmp(m, "deep") == 0) mode = MR_PC_DEEP;
            else { usage(); return 2; }
        } else if (strcmp(a, "--target") == 0 && i + 1 < argc) {
            if (parse_size(argv[++i], &target) != 0) { usage(); return 2; }
            target_kind = MR_PC_TARGET_NONE;
        } else if (strcmp(a, "--target-available") == 0 && i + 1 < argc) {
            if (parse_size(argv[++i], &target) != 0) { usage(); return 2; }
            target_kind = MR_PC_TARGET_AVAILABLE;
        } else if (strcmp(a, "--target-used") == 0 && i + 1 < argc) {
            if (parse_size(argv[++i], &target) != 0) { usage(); return 2; }
            target_kind = MR_PC_TARGET_USED;
        } else if (strcmp(a, "--settle") == 0 && i + 1 < argc) {
            uint64_t sec = 0;
            if (parse_size(argv[++i], &sec) != 0) { usage(); return 2; }
            settle_ms = sec * 1000ull;
        } else if (strcmp(a, "--max-request") == 0 && i + 1 < argc) {
            if (parse_size(argv[++i], &max_request) != 0) { usage(); return 2; }
        } else if (strcmp(a, "--max-batches") == 0 && i + 1 < argc) {
            uint64_t n = 0;
            if (parse_size(argv[++i], &n) != 0 || n > UINT32_MAX) { usage(); return 2; }
            max_batches = (uint32_t)n;
        } else if (strcmp(a, "--allow-anon") == 0) {
            allow_anon = 1;
        } else if (strcmp(a, "--no-anon") == 0) {
            no_anon = 1;
        } else if (strcmp(a, "--scope") == 0 && i + 1 < argc) {
            if (scope_count >= 64) { usage(); return 2; }
            scopes[scope_count++] = argv[++i];
        } else if (strcmp(a, "--help") == 0 || strcmp(a, "-h") == 0) {
            usage(); return 0;
        } else {
            usage(); return 2;
        }
    }
    if (allow_anon && no_anon) { usage(); return 2; }
    int effective_allow_anon = allow_anon && mode != MR_PC_QUICK ? 1 : 0;
    if (!do_status && !do_clean && !do_report) do_status = 1;
    if (do_report) {
        const char *dir = state_dir();
        char path[640];
        snprintf(path, sizeof path, "%s/last-clean.json", dir);
        char *text = NULL;
        int report_rc = dir[0] != '\0' ? read_file_all(path, &text) : -1;
        if (report_rc == 0) {
            fputs(text, stdout);
            free(text);
            return 0;
        }
        if (report_rc == -2) {
            fprintf(stderr, "memreduct-cli: failed to read report\n");
            return 1;
        }
        do_status = 1;
    }
    if (do_status) print_status(json);
    if (do_clean) {
        struct mr_pc_config cfg;
        mr_pc_config_default(&cfg);
        cfg.mode = mode;
        cfg.target_bytes = target;
        cfg.target_kind = target_kind;
        cfg.settle_ms = settle_ms;
        cfg.max_request_bytes = max_request;
        cfg.max_batches = max_batches;
        cfg.allow_anon = effective_allow_anon;
        struct mr_pc_result_v2 res;
        int rc = scope_count > 0
            ? mr_pc_run_enrolled_v2(&cfg, scopes, scope_count, &res)
            : mr_pc_run_v2(&cfg, &res);
        const char *mode_name = mode == MR_PC_QUICK ? "quick" :
                                (mode == MR_PC_DEEP ? "deep" : "smart");
        if (rc == 0) write_report(&res, &cfg, mode_name);
        if (json) print_result(&res, 1, effective_allow_anon);
        else {
            printf("\n--- clean result ---\n");
            print_result(&res, 0, effective_allow_anon);
        }
        return rc == 0 ? 0 : 1;
    }
    return 0;
}
