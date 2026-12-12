/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * D2 self-built memory load, for experiments inside a throwaway cgroup only.
 *
 * Creates its own pressure, on itself: it never touches any other process,
 * any file outside its workdir, or any global system state. Designed for the
 * Q16/Q17 precedent: start it, move its pid into a disposable cgroup, let it
 * fill with anonymous pages and file cache, watch what a scoped reclaim of
 * that cgroup actually does.
 *
 * Phases:
 *   alloc   - malloc+touch --anon-mib MiB of anonymous memory
 *   fill    - create workdir/workload.bin (--file-mib MiB, random bytes),
 *             sync it, then read it all back so the cache is clean and
 *             charged to the cgroup this process runs in
 *   steady  - until the duration ends: re-touch every anonymous page once per
 *             interval (keeps them live), re-read a random 10% window of the
 *             workload file (the working set that refaults would hurt), and
 *             append one JSON report line with RSS
 *
 * Report lines are the liveness evidence: a gap means the process was
 * stalled, the orchestrator measures the gaps.
 *
 * Usage: d2_loadgen --anon-mib N --file-mib N --workdir DIR --duration-s S
 *                   [--interval-s 1] [--report PATH]
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static unsigned long long mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (unsigned long long)ts.tv_sec * 1000ull +
           (unsigned long long)(ts.tv_nsec / 1000000ull);
}

static unsigned long long wall_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (unsigned long long)ts.tv_sec;
}

/* Resident pages of this process, from /proc/self/statm (field 2). */
static unsigned long rss_kib(void)
{
    FILE *fh = fopen("/proc/self/statm", "r");
    if (fh == NULL) return 0;
    unsigned long total = 0, resident = 0;
    if (fscanf(fh, "%lu %lu", &total, &resident) != 2) resident = 0;
    fclose(fh);
    return resident * 4ul; /* 4 KiB pages to KiB */
}

static void report(FILE *out, const char *phase, unsigned long long t_ms)
{
    if (out == NULL) return;
    fprintf(out, "{\"t_mono_ms\":%llu,\"wall_s\":%llu,\"phase\":\"%s\","
                 "\"rss_kib\":%lu}\n",
            (unsigned long long)t_ms, wall_s(), phase, rss_kib());
    fflush(out);
}

int main(int argc, char **argv)
{
    unsigned long anon_mib = 0, file_mib = 0, duration_s = 60, interval_s = 1;
    const char *workdir = NULL, *report_path = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--anon-mib") && i + 1 < argc)
            anon_mib = strtoul(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--file-mib") && i + 1 < argc)
            file_mib = strtoul(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--duration-s") && i + 1 < argc)
            duration_s = strtoul(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--interval-s") && i + 1 < argc)
            interval_s = strtoul(argv[++i], NULL, 10);
        else if (!strcmp(argv[i], "--workdir") && i + 1 < argc)
            workdir = argv[++i];
        else if (!strcmp(argv[i], "--report") && i + 1 < argc)
            report_path = argv[++i];
        else { fprintf(stderr, "bad arg %s\n", argv[i]); return 2; }
    }
    if (workdir == NULL || anon_mib == 0) {
        fprintf(stderr, "need --workdir and --anon-mib\n");
        return 2;
    }

    FILE *rep = report_path ? fopen(report_path, "w") : NULL;
    unsigned long long t0 = mono_ms();

    /* Phase alloc: anonymous pages, one byte written per 4 KiB page. */
    size_t anon_bytes = (size_t)anon_mib * 1024ull * 1024ull;
    char *anon = malloc(anon_bytes);
    if (anon == NULL) { fprintf(stderr, "anon alloc failed\n"); return 1; }
    memset(anon, 0x5A, anon_bytes);
    report(rep, "alloc", mono_ms() - t0);

    /* Phase fill: own file, random content, synced, read back clean. */
    char path[1024];
    snprintf(path, sizeof(path), "%s/workload.bin", workdir);
    unsigned long file_touched_mib = 0;
    if (file_mib > 0) {
        FILE *fh = fopen(path, "wb");
        if (fh == NULL) { perror("workload"); return 1; }
        char chunk[65536];
        for (size_t i = 0; i < sizeof(chunk); i++) chunk[i] = (char)(i * 7);
        for (unsigned long mib = 0; mib < file_mib; mib++) {
            for (int i = 0; i < 16; i++) {
                if (fwrite(chunk, 1, sizeof(chunk), fh) != sizeof(chunk)) {
                    fprintf(stderr, "short write\n");
                    return 1;
                }
            }
            /* churn the content so pages are distinct, not one hot block */
            for (size_t i = 0; i < sizeof(chunk); i += 4096) chunk[i]++;
        }
        if (fclose(fh) != 0) { perror("close"); return 1; }
        file_touched_mib = file_mib;
        int dfd = open(workdir, O_RDONLY | O_DIRECTORY);
        if (dfd >= 0) { (void)fsync(dfd); close(dfd); }
        /* read it all back: clean cache, charged to this cgroup */
        int rfd = open(path, O_RDONLY | O_CLOEXEC);
        if (rfd >= 0) {
            char sink[65536];
            while (read(rfd, sink, sizeof(sink)) > 0) {}
            close(rfd);
        }
    }
    report(rep, "fill", mono_ms() - t0);

    /* Phase steady: keep the anon set live, keep a moving window of the file
     * warm, report every interval. Reading the SAME window every interval
     * would make refaults cheap; a moving window is a fairer working set. */
    unsigned long long deadline_s = wall_s() + duration_s;
    unsigned long window_mib = file_mib > 10 ? file_mib / 10 : 1;
    unsigned long seed = 0x9E3779B9u ^ (unsigned long)wall_s();
    while (wall_s() < deadline_s) {
        /* touch every anonymous page (read is enough to keep it mapped) */
        unsigned long long live = 0;
        for (size_t off = 0; off < anon_bytes; off += 4096) {
            live += (unsigned char)anon[off];
        }
        /* keep the sum observable so the touch loop cannot be optimised out */
        *(volatile unsigned long long *)&live = live;
        if (file_mib > 0) {
            unsigned long start = seed % (file_mib > window_mib
                                              ? file_mib - window_mib : 1);
            seed = seed * 6364136223846793005ull + 1442695040888963407ull;
            int rfd = open(path, O_RDONLY | O_CLOEXEC);
            if (rfd >= 0) {
                char buf[4096];
                unsigned long long span =
                    (unsigned long long)window_mib * 1024 * 1024;
                (void)lseek(rfd, (off_t)(start * 1024ull * 1024), SEEK_SET);
                unsigned long long got = 0;
                while (got < span && read(rfd, buf, sizeof(buf)) > 0) {
                    got += sizeof(buf);
                }
                close(rfd);
            }
        }
        report(rep, "steady", mono_ms() - t0);
        sleep(interval_s ? interval_s : 1);
    }
    report(rep, "done", mono_ms() - t0);
    if (rep) fclose(rep);
    free(anon);
    fprintf(stderr, "loadgen done: anon=%luMiB file_touched=%luMiB\n",
            anon_mib, file_touched_mib);
    return 0;
}
