"""R18 multi-device ZRAM pool accounting tests.

Compiles a tiny harness against native/zram_stats.h and drives it with a
fixture sysfs tree plus /proc/swaps text. No host sysfs is touched.
"""

import json
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE = ROOT / "native"

HARNESS = r'''
#include <stdio.h>
#include "zram_stats.h"

static void print_pool(const char *label, const struct mr_zram_pool *p) {
    printf("{\"label\":\"%s\",\"count\":%d,\"any_readable\":%d,"
           "\"healthy_count\":%d,\"unhealthy_count\":%d,"
           "\"healthy_swap_count\":%d,\"unhealthy_swap_count\":%d,"
           "\"healthy_unlimited\":%d,\"swaps_readable\":%d,"
           "\"total_orig\":%lld,\"total_compr\":%lld,\"total_used\":%lld,"
           "\"healthy_swap_orig\":%lld,\"healthy_swap_compr\":%lld,"
           "\"healthy_swap_used\":%lld,\"healthy_swap_ratio_centi\":%lld,"
           "\"swap_zram_size_kb\":%lld,\"swap_zram_used_kb\":%lld,"
           "\"swap_disk_size_kb\":%lld,\"swap_disk_used_kb\":%lld,"
           "\"devices\":[",
           label, p->count, p->any_readable, p->healthy_count, p->unhealthy_count,
           p->healthy_swap_count, p->unhealthy_swap_count, p->healthy_unlimited,
           p->swaps_readable, (long long)p->total_orig, (long long)p->total_compr,
           (long long)p->total_used, (long long)p->healthy_swap_orig,
           (long long)p->healthy_swap_compr, (long long)p->healthy_swap_used,
           (long long)p->healthy_swap_ratio_centi, (long long)p->swap_zram_size_kb,
           (long long)p->swap_zram_used_kb, (long long)p->swap_disk_size_kb,
           (long long)p->swap_disk_used_kb);
    for (int i = 0; i < p->count; i++) {
        const struct mr_zram_dev *d = &p->dev[i];
        printf("%s{\"name\":\"%s\",\"readable\":%d,\"healthy\":%d,"
               "\"degraded\":%d,\"in_swaps\":%d,\"priority\":%d,"
               "\"disksize\":%lld,\"orig\":%lld,\"compr\":%lld,\"used\":%lld,"
               "\"limit\":%lld,\"failed_reads\":%lld,\"failed_writes\":%lld,"
               "\"swap_size_kb\":%lld,\"swap_used_kb\":%lld,\"ratio_centi\":%lld,"
               "\"algorithm\":\"%s\"}",
               i ? "," : "", d->name, d->readable, d->healthy, d->degraded,
               d->in_swaps, d->priority, (long long)d->disksize,
               (long long)d->orig, (long long)d->compr, (long long)d->used,
               (long long)d->limit, (long long)d->failed_reads,
               (long long)d->failed_writes, (long long)d->swap_size_kb,
               (long long)d->swap_used_kb, (long long)d->ratio_centi,
               d->algorithm);
    }
    printf("]}");
}

int main(int argc, char **argv) {
    if (argc < 4) return 2;
    struct mr_zram_pool p;
    if (mr_zram_pool_read(argv[1], argv[2], &p) != 0) return 3;
    unsigned long long reserve = 0, min_ratio = 0;
    sscanf(argv[3], "%llu", &reserve);
    if (argc > 4) sscanf(argv[4], "%llu", &min_ratio);
    uint64_t anon = 0, logical = 0, physical = 0;
    int unlimited = 0;
    (void)mr_zram_pool_room(&p, reserve, (uint32_t)min_ratio, &anon, &logical,
                            &physical, &unlimited);
    printf("{\"pool\":");
    print_pool("pool", &p);
    printf(",\"room\":{\"anon\":%llu,\"logical\":%llu,\"physical\":%llu,\"unlimited\":%d}}",
           (unsigned long long)anon, (unsigned long long)logical,
           (unsigned long long)physical, unlimited);
    return 0;
}
'''


def write_device(root, name, disksize, orig, compr, used, limit, max_used,
                 failed_reads=0, failed_writes=0, algorithm='[zstd]'):
    d = root / 'sys' / 'block' / name
    d.mkdir(parents=True, exist_ok=True)
    (d / 'disksize').write_text(f'{disksize}\n')
    (d / 'mm_stat').write_text(
        f'{orig} {compr} {used} {limit} {max_used} 0 0 0 0 0 0 0\n')
    (d / 'io_stat').write_text(
        f'{failed_reads} {failed_writes} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n')
    (d / 'comp_algorithm').write_text(f'lzo lz4 {algorithm} deflate\n')


class ZramPoolTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.bin = self.root / 'zram_harness'
        src = self.root / 'harness.c'
        src.write_text(HARNESS)
        subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                        '-pedantic', '-I', str(NATIVE), str(src), '-o', str(self.bin)],
                       check=True, capture_output=True, text=True)

    def run_pool(self, swaps, reserve=256 * 1024 * 1024, min_ratio=120):
        swaps_path = self.root / 'swaps'
        swaps_path.write_text(swaps)
        out = subprocess.run([str(self.bin), str(self.root / 'sys'),
                              str(swaps_path), str(reserve), str(min_ratio)],
                             check=True, capture_output=True, text=True).stdout
        return json.loads(out)

    def test_multi_device_pool_health_room_and_swap_only_accounting(self):
        write_device(self.root, 'zram0', 16 * 1024**3, 1024**3, 300 * 1024**2,
                     310 * 1024**2, 0, 400 * 1024**2)
        write_device(self.root, 'zram1', 1024**3, 900 * 1024**2, 400 * 1024**2,
                     430 * 1024**2, 512 * 1024**2, 512 * 1024**2,
                     failed_writes=138824)
        write_device(self.root, 'zram2', 1024**3, 100 * 1024**2, 50 * 1024**2,
                     100 * 1024**2, 512 * 1024**2, 512 * 1024**2)
        write_device(self.root, 'zram3', 1024**3, 100 * 1024**2, 50 * 1024**2,
                     100 * 1024**2, 200 * 1024**2, 200 * 1024**2,
                     failed_reads=1)
        # zram4 has no mm_stat: present but unreadable.
        d = self.root / 'sys' / 'block' / 'zram4'
        d.mkdir(parents=True)
        (d / 'disksize').write_text(f'{1024**3}\n')
        # Non-device names must be ignored even when they contain zram.
        (self.root / 'sys' / 'block' / 'zramfoo').mkdir()
        (self.root / 'sys' / 'block' / 'zram').mkdir()
        swaps = (
            'Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'
            '/dev/zram0\t\t\tpartition\t16777216\t1048576\t\t100\n'
            '/dev/zram1\t\t\tpartition\t1048576\t1048576\t\t200\n'
            '/dev/zram3\t\t\tpartition\t1048576\t1024\t\t300\n'
            '/swap/file\t\t\tfile\t\t8388608\t4194304\t\t0\n')
        out = self.run_pool(swaps)
        pool = out['pool']
        self.assertEqual(pool['count'], 5)
        self.assertEqual(pool['healthy_count'], 3)
        self.assertEqual(pool['unhealthy_count'], 2)
        self.assertEqual(pool['healthy_swap_count'], 2)
        self.assertEqual(pool['unhealthy_swap_count'], 1)
        self.assertEqual(pool['healthy_unlimited'], 1)
        self.assertEqual(pool['swap_zram_size_kb'], 16777216 + 1048576 + 1048576)
        self.assertEqual(pool['swap_zram_used_kb'], 1048576 + 1048576 + 1024)
        self.assertEqual(pool['swap_disk_size_kb'], 8388608)
        self.assertEqual(pool['swap_disk_used_kb'], 4194304)
        devs = {d['name']: d for d in pool['devices']}
        self.assertNotIn('zramfoo', devs)
        self.assertNotIn('zram', devs)
        self.assertEqual(devs['zram1']['healthy'], 1)
        self.assertEqual(devs['zram1']['degraded'], 1)
        self.assertEqual(devs['zram1']['failed_writes'], 138824)
        self.assertEqual(devs['zram1']['algorithm'], 'zstd')
        self.assertEqual(devs['zram2']['in_swaps'], 0)
        self.assertEqual(devs['zram3']['healthy'], 0)
        self.assertEqual(devs['zram4']['readable'], 0)
        # zram0 is unlimited swap: anon room is its logical room, not the sum
        # with zram1. zram1's 82 MiB physical room is below the 256 MiB reserve.
        logical0 = 16 * 1024**3 - 1024**3
        self.assertEqual(out['room']['anon'], logical0)
        self.assertEqual(out['room']['logical'], logical0)
        # Physical room includes the non-swap zram2 (512 - 100 - 256 = 156 MiB)
        # but not zram1 (82 MiB is below the 256 MiB reserve).
        self.assertEqual(out['room']['physical'], 156 * 1024**2)
        self.assertEqual(out['room']['unlimited'], 1)

    def test_limited_swap_device_room_uses_physical_cost_not_logical_sum(self):
        write_device(self.root, 'zram0', 4 * 1024**3, 1024**3, 512 * 1024**2,
                     600 * 1024**2, 1024 * 1024**2, 700 * 1024**2)
        write_device(self.root, 'zram2', 4 * 1024**3, 1024**3, 512 * 1024**2,
                     600 * 1024**2, 1024 * 1024**2, 700 * 1024**2)
        swaps = (
            'Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'
            '/dev/zram0\t\t\tpartition\t4194304\t1024000\t\t100\n'
            '/dev/zram2\t\t\tpartition\t4194304\t1024000\t\t200\n')
        out = self.run_pool(swaps, reserve=256 * 1024 * 1024, min_ratio=120)
        # Each device has 1024 MiB limit - 600 MiB used = 424 MiB physical;
        # after 256 MiB reserve, 168 MiB physical each, ratio 2.0 -> 336 MiB
        # anon each, capped by logical 3072 MiB. The pool reports the largest
        # single-device room, never the 672 MiB sum.
        self.assertEqual(out['room']['physical'], 2 * 168 * 1024**2)
        self.assertEqual(out['room']['anon'], 336 * 1024**2)
        self.assertEqual(out['room']['logical'], 3072 * 1024**2)
        self.assertEqual(out['room']['unlimited'], 0)

    def test_historical_failed_writes_do_not_mark_unhealthy_but_delta_does(self):
        write_device(self.root, 'zram1', 1024**3, 900 * 1024**2, 400 * 1024**2,
                     430 * 1024**2, 512 * 1024**2, 512 * 1024**2,
                     failed_writes=138824)
        swaps = ('Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'
                 '/dev/zram1\t\t\tpartition\t1048576\t1048576\t\t200\n')
        before = self.run_pool(swaps)['pool']
        self.assertEqual(before['healthy_count'], 1)
        self.assertEqual(before['unhealthy_count'], 0)
        # A new failed write is caught by the delta even though the device is
        # still operational.
        write_device(self.root, 'zram1', 1024**3, 900 * 1024**2, 400 * 1024**2,
                     430 * 1024**2, 512 * 1024**2, 512 * 1024**2,
                     failed_writes=138825)
        after = self.run_pool(swaps)['pool']
        self.assertEqual(after['healthy_count'], 1)
        self.assertEqual(after['unhealthy_count'], 0)
        # The delta is computed by a separate harness mode below.
        delta_src = self.root / 'delta.c'
        delta_src.write_text(r'''
#include <stdio.h>
#include "zram_stats.h"
int main(int argc, char **argv) {
    (void)argc;
    struct mr_zram_pool a, b;
    if (mr_zram_pool_read(argv[1], argv[2], &a) != 0) return 2;
    if (mr_zram_pool_read(argv[3], argv[4], &b) != 0) return 3;
    struct mr_zram_delta d;
    mr_zram_pool_delta(&a, &b, &d);
    printf("%d %d %lld %d %d\\n", d.failed_increased, d.unhealthy_grew,
           (long long)d.failed_writes, d.healthy_grew, d.devices_changed);
    return 0;
}
''')
        delta_bin = self.root / 'delta'
        subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                        '-pedantic', '-I', str(NATIVE), str(delta_src), '-o', str(delta_bin)],
                       check=True, capture_output=True, text=True)
        # Build a before tree with 138824 and an after tree with 138825.
        before_root = self.root / 'before'
        after_root = self.root / 'after'
        for root, fw in ((before_root, 138824), (after_root, 138825)):
            write_device(root, 'zram1', 1024**3, 900 * 1024**2, 400 * 1024**2,
                         430 * 1024**2, 512 * 1024**2, 512 * 1024**2,
                         failed_writes=fw)
        out = subprocess.run([str(delta_bin), str(before_root / 'sys'), str(self.root / 'swaps'),
                              str(after_root / 'sys'), str(self.root / 'swaps')],
                             check=True, capture_output=True, text=True).stdout.split()
        self.assertEqual(out[0], '1')
        self.assertEqual(out[1], '0')
        self.assertEqual(out[2], '1')
        # Same counters: no false positive.
        out = subprocess.run([str(delta_bin), str(after_root / 'sys'), str(self.root / 'swaps'),
                              str(after_root / 'sys'), str(self.root / 'swaps')],
                             check=True, capture_output=True, text=True).stdout.split()
        self.assertEqual(out[0], '0')
        self.assertEqual(out[1], '0')

    def test_non_contiguous_and_missing_swaps_are_honest(self):
        write_device(self.root, 'zram0', 1024**3, 100 * 1024**2, 50 * 1024**2,
                     60 * 1024**2, 0, 60 * 1024**2)
        write_device(self.root, 'zram2', 1024**3, 100 * 1024**2, 50 * 1024**2,
                     60 * 1024**2, 0, 60 * 1024**2)
        swaps = ('Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'
                 '/dev/zram0\t\t\tpartition\t1048576\t60000\t\t100\n')
        out = self.run_pool(swaps)
        self.assertEqual(out['pool']['count'], 2)
        self.assertEqual(out['pool']['healthy_swap_count'], 1)
        self.assertEqual(out['pool']['healthy_unlimited'], 1)
        # zram2 is not in /proc/swaps, so it contributes no anon/logical room.
        self.assertEqual(out['room']['anon'], 1024**3 - 100 * 1024**2)
        self.assertEqual(out['room']['logical'], 1024**3 - 100 * 1024**2)
        # Missing swaps file: swaps_readable=0 and no swap-only room.
        out = subprocess.run([str(self.bin), str(self.root / 'sys'),
                              str(self.root / 'missing-swaps'), str(256 * 1024**2), '120'],
                             check=True, capture_output=True, text=True).stdout
        missing = json.loads(out)
        self.assertEqual(missing['pool']['swaps_readable'], 0)
        self.assertEqual(missing['room']['anon'], 0)
        self.assertEqual(missing['room']['logical'], 0)


if __name__ == '__main__':
    unittest.main()
