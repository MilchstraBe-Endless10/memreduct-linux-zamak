/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * ZRAM read-only status (PRD F-06, phase 1).
 *
 * WHAT THIS IS: a detector. It reads the ZRAM configuration this machine
 * already has -- /proc/swaps plus /sys/block/<dev>/{disksize,comp_algorithm,
 * mm_stat} -- and reports it. It is the answer to "what is my swap actually
 * doing", which the honest-measurement rules need before any number that
 * mentions zram can be trusted.
 *
 * WHAT THIS DELIBERATELY IS NOT: a policy. PRD F-06 pairs the read-only view
 * with an OPTIONAL controlled policy (change disksize, stop a zram device,
 * swapoff). That half is explicitly out of scope here and is not implemented
 * anywhere in this file or in the GUI that displays it: there is no write
 * path, no shell-out, no swapon/swapoff/zramctl invocation, and no code that
 * even knows how to change a disksize. The only file operations in this unit
 * are fopen(..., "r") and directory reads.
 *
 * The self-test at the bottom of zram_status.c asserts that the compiled text
 * contains no write call and no swapoff/swapon/zramctl string, so the absence
 * is checked mechanically rather than promised in a comment.
 *
 * Every failure is reported as "not available + reason". A missing file, an
 * unreadable file (the standalone mem_used_max node is gated on this kernel)
 * parser does not recognise all end in a visible reason, never in a zero that
 * could be mistaken for a measurement.
 */
#ifndef MEMREDUCT_ZRAM_STATUS_H
#define MEMREDUCT_ZRAM_STATUS_H

#include <stdint.h>

#define MR_ZRAM_PATH_CAP 256
#define MR_ZRAM_NAME_CAP 96
#define MR_ZRAM_ALGO_CAP 64
#define MR_ZRAM_DEVICES_MAX 8

/* MR_ZRAM_* return codes. 0 means "the file was read and parsed". Every other
 * value is a reason, and every reason has a name (mr_zram_status_name). */
#define MR_ZRAM_OK 0
#define MR_ZRAM_USAGE 1          /* caller passed a path the parser rejects */
#define MR_ZRAM_E_NO_SWAPS 2     /* /proc/swaps could not be read */
#define MR_ZRAM_E_UNPARSED 3     /* /proc/swaps header not understood */
#define MR_ZRAM_E_NO_SYSFS 4     /* /sys/block/<dev> could not be opened */
#define MR_ZRAM_E_NO_DISKSIZE 5  /* disksize missing or unreadable */
#define MR_ZRAM_E_DISKSIZE_FMT 6 /* disksize is not a plain decimal byte count */
#define MR_ZRAM_E_DISKSIZE_ZERO 7/* device exists but has no configured size */
#define MR_ZRAM_E_NO_MMSTAT 8    /* mm_stat missing or unreadable */
#define MR_ZRAM_E_MMSTAT_FMT 9   /* mm_stat is missing one of the five fields */
#define MR_ZRAM_E_ALGO_MISSING 10/* neither comp_algorithm nor algorithm exists */
#define MR_ZRAM_E_ALGO_NOMARK 11 /* comp_algorithm parsed, no [current] marker */

/* One swap that lives on a zram block device, as /proc/swaps reports it. */
struct mr_zram_swap {
    char file[MR_ZRAM_PATH_CAP]; /* "name" in the kernel's own words */
    char dev[32];                /* block device name: zram0 */
    char type[MR_ZRAM_NAME_CAP]; /* "partition" / "file" */
    uint64_t size_kib;
    uint64_t used_kib;
    int32_t priority;
    int has_priority;
};

/* Everything read for one zram device. `ok` is the single verdict; when it is
 * 0 every field below was read, and when it is not, `reason` says why and the
 * unavailable fields stay -1 / "" so they cannot be mistaken for zeros. */
struct mr_zram_device {
    char dev[32];
    char path[MR_ZRAM_PATH_CAP];
    int64_t ok;
    char reason[MR_ZRAM_PATH_CAP];
    /* /proc/swaps row for this device (present only when it is in use). */
    int64_t swapped;
    uint64_t size_kib;
    uint64_t used_kib;
    int64_t priority;
    /* /sys/block/<dev> */
    int64_t disksize_bytes;
    char algorithm[MR_ZRAM_ALGO_CAP]; /* "[zstd]" -> "zstd" */
    int64_t orig_data_bytes;
    int64_t compr_data_bytes;
    int64_t mem_used_bytes;
    int64_t mem_limit_bytes;
    /* Peak compressed payload. Comes from mm_stat[4], which the kernel fills
     * on the same read as every other field on this row. The standalone
     * mem_used_max node duplicates it and is gated even though it reads 0444
     * on this kernel, so it is only a CROSS-CHECK: mem_used_max_bytes stays a
     * real measurement when that node fails, and mem_used_max_reason records
     * why the cross-check did not happen. -1 means genuinely no value. */
    int64_t mem_used_max_bytes;
    char mem_used_max_reason[MR_ZRAM_PATH_CAP];
};

struct mr_zram_report {
    int64_t ok;
    char reason[MR_ZRAM_PATH_CAP];
    int64_t device_count;
    int64_t zram_devices;
    int64_t other_swaps; /* swapfiles etc. -- displayed, never touched */
    struct mr_zram_swap swaps[MR_ZRAM_DEVICES_MAX * 2];
    struct mr_zram_device devices[MR_ZRAM_DEVICES_MAX];
};

/* ---- pure parsers (no I/O; used by both the reader and the tests) ------- */

/* Parse /proc/swaps. Returns MR_ZRAM_OK or a reason; fills `swaps`/counts. */
int64_t mr_zram_parse_swaps(const char *text, struct mr_zram_swap *swaps,
                            int64_t cap_swaps, int64_t *out_count,
                            int64_t *out_zram, int64_t *out_other);

/* Parse one mm_stat line. `out` holds five values in file order:
 * orig_data_size, compr_data_size, mem_used_total, mem_limit, mem_used_max. */
int64_t mr_zram_parse_mm_stat(const char *text, int64_t out[5]);

/* Parse comp_algorithm ("lzo-rle lzo [lz4] zstd") into `out` (current only).
 * On MR_ZRAM_E_ALGO_NOMARK `*out_alternatives` still counts the tokens so the
 * GUI can say "listed but no current marker" instead of "nothing there". */
int64_t mr_zram_parse_algorithm(const char *text, char *out, int64_t cap,
                                int64_t *out_alternatives);

/* Parse a single unsigned decimal line (disksize). Rejects signs, spaces and
 * trailing junk; saturates nothing. */
int64_t mr_zram_parse_bytes(const char *text, int64_t *out);

/* "zram0" from "/dev/zram0" (or "zram0"); 0 when there is no device name. */
int64_t mr_zram_device_name(const char *swap_path, char *out, int64_t cap);

/* ---- machine reader (the only I/O in this unit) ------------------------ */

/* Read the real system. `proc_swaps` and `sys_block` are injectable so tests
 * can point at a fixture tree; passing NULL means /proc/swaps and
 * /sys/block. Never returns -1: every failure is inside report->ok/reason. */
int64_t mr_zram_read_report(const char *proc_swaps, const char *sys_block,
                            struct mr_zram_report *out);

/* Read one device directory directly (sysfs base + name). */
int64_t mr_zram_read_device(const char *sys_block, const char *dev,
                            struct mr_zram_device *out);

/* Human-readable name for a reason code (never NULL). */
const char *mr_zram_status_name(int64_t code);


/* ---- GUI bridge -------------------------------------------------------- */
/* Zamak FFI carries scalars and strings only, so the reader's snapshot is
 * published here as a process-global that the GUI reads field by field
 * after one refresh. Every getter without an index answers about device 0,
 * the one the GUI's single row displays; every getter with an index returns
 * -1 / "" when that device does not exist, which is the same sentinel the
 * rest of the project uses for "no measurement". */

/* Re-read the machine. Returns the report's ok code (0 = readable). This is
 * the ONLY function the GUI calls that touches /proc or /sys. */
int64_t mr_zram_gui_refresh(void);

/* Free-text reason when the report could not be produced at all. */
const char *mr_zram_gui_reason(void);

/* How many zram devices are in use as swap (0 = none in use). */
int64_t mr_zram_gui_device_count(void);

/* Per-device fields. Index 0 is the device the GUI panel shows. */
const char *mr_zram_gui_dev(int64_t i);
int64_t mr_zram_gui_ok(int64_t i);
const char *mr_zram_gui_dev_reason(int64_t i);
int64_t mr_zram_gui_size_kib(int64_t i);
int64_t mr_zram_gui_used_kib(int64_t i);
int64_t mr_zram_gui_priority(int64_t i);
int64_t mr_zram_gui_disksize(int64_t i);
const char *mr_zram_gui_algorithm(int64_t i);
int64_t mr_zram_gui_orig_bytes(int64_t i);
int64_t mr_zram_gui_compr_bytes(int64_t i);
int64_t mr_zram_gui_mem_used(int64_t i);
int64_t mr_zram_gui_mem_limit(int64_t i);
int64_t mr_zram_gui_mem_used_max(int64_t i);
const char *mr_zram_gui_mem_used_max_reason(int64_t i);

/* Whether zram0 exists on this machine at all, independent of /proc/swaps.
 * The GUI needs the difference between "no zram hardware" and "zram exists
 * but nothing is swapped to it": those are two different honest sentences.
 * Returns 1 when /sys/block/zram0 is readable. */
int64_t mr_zram_gui_device_present(void);

/* R17: sum mm_stat fields across every readable ZRAM device and format one
 * synthetic mm_stat line for the existing diagnostics/planner parsers.  The
 * returned buffer is static and valid until the next call.  Empty string when
 * no readable ZRAM device exists. */
const char *mr_zram_gui_mm_stat_summary(void);

/* The controlled policy that PRD F-06 marks optional. Constant 0 in this
 * build, and there is no function anywhere in this unit that could change
 * it: see the phase-2 note in zram_status.c. */
int64_t mr_zram_gui_policy_state(void);

/* R18 multi-device pool view (read-only, refreshed with mr_zram_gui_refresh). */
int64_t mr_system_page_size(void);
int64_t mr_zram_gui_pool_device_count(void);
int64_t mr_zram_gui_pool_healthy_count(void);
int64_t mr_zram_gui_pool_unhealthy_count(void);
int64_t mr_zram_gui_pool_disksize(void);
int64_t mr_zram_gui_pool_orig(void);
int64_t mr_zram_gui_pool_compr(void);
int64_t mr_zram_gui_pool_used(void);
int64_t mr_zram_gui_pool_room_anon(void);
int64_t mr_zram_gui_pool_room_physical(void);
int64_t mr_zram_gui_pool_room_logical(void);
int64_t mr_zram_gui_pool_unlimited(void);
const char *mr_zram_gui_pool_algorithm(void);
int64_t mr_zram_gui_pool_swap_used_kb(void);
int64_t mr_zram_gui_pool_swap_size_kb(void);
int64_t mr_zram_gui_pool_failed_writes(void);

/* Number of non-zram swap entries seen (swapfiles). Read for the reason text
 * only -- the GUI never touches them. */
int64_t mr_zram_gui_other_swap_count(void);

#endif