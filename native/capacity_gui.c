/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Thin read-only bridge between the Zamak GUI (q18/d-product-ui) and the
 * capacity ledger / budget gate (Q18 line A, native/capacity_ledger.{c,h},
 * imported verbatim from commit 0f5ce46e481a4c638c80f91e84e18b9e81d2d0e2).
 *
 * The Zamak C ABI carries scalars and strings only, so mr_cap_budget_query()'s
 * struct out-parameter cannot cross it directly.  This unit adapts it:
 *
 *   - mr_cap_gui_refresh() takes ONE fresh ledger sample and runs the pure
 *     budget query on it, storing the result in a small static snapshot.
 *   - every mr_cap_gui_* getter reads that snapshot without any I/O, so all
 *     rows a panel draws come from the same instant ("one snapshot per panel,
 *     redraw never re-reads").
 *
 * Side-effect contract: this unit only READS /proc, /sys/fs/cgroup and
 * /sys/block/zram0 through capacity_ledger.c.  It performs no writes, spawns
 * nothing, changes no reclaim policy, and gates nothing by itself: the caller
 * in main.zm keeps its own gate and merely displays the verdict as a second,
 * independent line of evidence beside the existing PSI read.
 */

#include "capacity_ledger.h"

#include <stdint.h>
#include <string.h>

/* Latest snapshot, refreshed only by mr_cap_gui_refresh(). */
static struct {
    int valid;      /* a refresh has run */
    int read_ok;    /* ledger read + budget query both succeeded */
    struct mr_cap_budget budget;
} cap_last;

int64_t mr_cap_gui_refresh(void)
{
    struct mr_cap_ledger led;
    struct mr_cap_config cfg;

    cap_last.valid = 1;
    cap_last.read_ok = 0;
    memset(&cap_last.budget, 0, sizeof cap_last.budget);
    if (mr_cap_ledger_read(NULL, &led) != 0) return -1;
    mr_cap_config_default(&cfg);
    if (mr_cap_budget_query(&led, &cfg, &cap_last.budget) != 0) return -2;
    cap_last.read_ok = 1;
    return 0;
}

/* Scalars. -1 means "no valid snapshot" (refresh failed or never ran). */

int64_t mr_cap_gui_class(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.cls;
}

int64_t mr_cap_gui_bottleneck_bits(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.bottleneck_bits;
}

int64_t mr_cap_gui_refuse_reason_bits(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.refuse_reason_bits;
}

int64_t mr_cap_gui_total_safe_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.total_safe_bytes;
}

int64_t mr_cap_gui_file_safe_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.file_safe_bytes;
}

int64_t mr_cap_gui_slab_safe_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.slab_safe_bytes;
}

int64_t mr_cap_gui_anon_cold_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.anon_cold_bytes;
}

int64_t mr_cap_gui_zram_room_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.zram_room_bytes;
}

int64_t mr_cap_gui_zram_net_gain_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.zram_net_gain_bytes;
}

int64_t mr_cap_gui_psi_centi(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.psi_some_centi;
}

int64_t mr_cap_gui_zram_slots_centi(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.zram_slots_used_centi;
}

int64_t mr_cap_gui_avail_floor_bytes(void)
{
    if (!cap_last.valid || !cap_last.read_ok) return -1;
    return (int64_t)cap_last.budget.avail_floor_bytes;
}

/* Strings. English forwards the ledger's own names; Chinese maps them here so
 * the bilingual UI keeps one source of truth per language.  Empty string when
 * there is no valid snapshot.  Static buffers: read by the draw pass only. */

static char cap_cls_buf[96];
static char cap_reason_buf[256];

const char *mr_cap_gui_class_name(int64_t zh)
{
    if (!cap_last.valid || !cap_last.read_ok) return "";
    switch (cap_last.budget.cls) {
    case MR_CAP_REFUSE:
        return (zh != 0) ? "拒绝执行" : mr_cap_class_name(MR_CAP_REFUSE);
    case MR_CAP_THROTTLE_FILE_ONLY:
        return (zh != 0) ? "限流：仅文件页" : mr_cap_class_name(MR_CAP_THROTTLE_FILE_ONLY);
    case MR_CAP_ALLOW:
        return (zh != 0) ? "允许执行" : mr_cap_class_name(MR_CAP_ALLOW);
    default:
        return "";
    }
}

const char *mr_cap_gui_refuse_reason_text(int64_t zh)
{
    uint32_t bits;
    size_t off = 0;
    int first = 1;

    cap_reason_buf[0] = '\0';
    if (!cap_last.valid || !cap_last.read_ok) return "";
    bits = cap_last.budget.refuse_reason_bits;
    if (bits == 0) return "";

    /* English forwards the ledger's own canonical names from
     * mr_cap_refuse_reason_name() bit by bit (psi_above_refuse, …); Chinese
     * maps each to a plain sentence. Multiple reasons are listed in bit
     * order, semicolon separated. */
    struct { uint32_t bit; const char *zh; } reasons[] = {
        { MR_CAP_RR_PSI_HIGH,      "系统压力过高" },
        { MR_CAP_RR_MISSING,       "证据不完整（部分读数缺失）" },
        { MR_CAP_RR_AVAIL_FLOOR,   "可用内存低于安全底线" },
        { MR_CAP_RR_NOTHING,       "没有可回收对象" },
    };

    for (size_t i = 0; i < sizeof reasons / sizeof reasons[0]; i++) {
        if ((bits & reasons[i].bit) == 0) continue;
        if (!first && off + 2 < sizeof cap_reason_buf) {
            cap_reason_buf[off++] = ';';
            cap_reason_buf[off++] = ' ';
        }
        const char *r = (zh != 0) ? reasons[i].zh
                                  : mr_cap_refuse_reason_name(reasons[i].bit);
        size_t len = strlen(r);
        if (off + len >= sizeof cap_reason_buf) break;
        memcpy(cap_reason_buf + off, r, len);
        off += len;
        first = 0;
    }
    cap_reason_buf[off] = '\0';
    return cap_reason_buf;
}

const char *mr_cap_gui_class_report(int64_t zh)
{
    /* One line per class naming what the gate allows, for the risk page. */
    if (!cap_last.valid || !cap_last.read_ok) return "";
    switch (cap_last.budget.cls) {
    case MR_CAP_REFUSE:
        return (zh != 0) ? "预算门拒绝：本次不提交任何回收请求。" : "Budget gate refuses: no reclaim request is submitted this round.";
    case MR_CAP_THROTTLE_FILE_ONLY:
        return (zh != 0) ? "预算门限流：仅允许文件页回收，其余类别不执行。" : "Budget gate throttles: file-page reclaim only, every other class skipped.";
    case MR_CAP_ALLOW:
        return (zh != 0) ? "预算门允许：按上述安全预算提交。" : "Budget gate allows: submit within the safe budget above.";
    default:
        return "";
    }
}
