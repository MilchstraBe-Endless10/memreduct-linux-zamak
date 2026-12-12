/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * D2 foreground responsiveness probe: repeated stat + open + 4 KiB read of
 * one page-cache resident file, the cheapest thing a "foreground app" does.
 * Read-only; never dirties or evicts the file it measures.
 *
 * Prints windowed percentiles as JSON lines (one per --window-s), so the
 * orchestrator can line latency up with the reclaim window instead of
 * averaging the whole run into one meaningless number.
 *
 * Usage: d2_latprobe FILE DURATION-S WINDOW-S REPORT-PATH
 */
#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int cmp_u64(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static unsigned long long mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (unsigned long long)ts.tv_sec * 1000ull +
           (unsigned long long)(ts.tv_nsec / 1000000ull);
}

int main(int argc, char **argv)
{
    if (argc != 5) {
        fputs("usage: d2_latprobe FILE DURATION-S WINDOW-S REPORT-PATH\n",
              stderr);
        return 2;
    }
    const char *path = argv[1];
    double seconds = atof(argv[2]);
    double window = atof(argv[3]);
    const char *report_path = argv[4];
    if (seconds <= 0.0) seconds = 2.0;
    if (window <= 0.0) window = 5.0;

    FILE *rep = fopen(report_path, "w");
    if (rep == NULL) { perror("latprobe report"); return 1; }

    char buf[4096];
    size_t cap = 200000, n = 0;
    uint64_t *samples = malloc(cap * sizeof(uint64_t));
    if (samples == NULL) { fputs("oom\n", stderr); return 1; }

    /* Warm one reference read so the first cold hit is not the p99. */
    int warm = open(path, O_RDONLY | O_CLOEXEC);
    if (warm < 0) { perror("latprobe: open"); return 1; }
    (void)read(warm, buf, sizeof(buf));
    close(warm);

    uint64_t started = now_ns();
    uint64_t deadline = started + (uint64_t)(seconds * 1e9);
    uint64_t window_ns = (uint64_t)(window * 1e9);
    uint64_t window_start = started;
    uint64_t win_p50 = 0, win_p99 = 0, win_max = 0;
    size_t win_n = 0;

    while (now_ns() < deadline) {
        uint64_t t0 = now_ns();
        struct stat st;
        (void)stat(path, &st);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) { ssize_t r = read(fd, buf, sizeof(buf)); (void)r; close(fd); }
        uint64_t dt = now_ns() - t0;
        if (n == cap) {
            cap *= 2;
            uint64_t *grown = realloc(samples, cap * sizeof(uint64_t));
            if (grown == NULL) break;
            samples = grown;
        }
        samples[n++] = dt;
        win_n++;
        if (now_ns() - window_start >= window_ns) {
            qsort(samples + (n - win_n), win_n, sizeof(uint64_t), cmp_u64);
            win_p50 = samples[n - win_n + (size_t)((double)(win_n - 1) * 0.50)];
            win_p99 = samples[n - win_n + (size_t)((double)(win_n - 1) * 0.99)];
            win_max = samples[n - 1];
            fprintf(rep,
                    "{\"t_mono_ms\":%llu,\"t_rel_ms\":%llu,\"window_s\":%.1f,\"n\":%zu,"
                    "\"p50_us\":%llu,\"p99_us\":%llu,\"max_us\":%llu}\n",
                    mono_ms(),
                    (unsigned long long)((window_start - started) / 1000000ull),
                    window, win_n, (unsigned long long)win_p50,
                    (unsigned long long)win_p99, (unsigned long long)win_max);
            fflush(rep);
            window_start = now_ns();
            win_n = 0;
        }
    }
    fclose(rep);
    free(samples);
    return 0;
}
