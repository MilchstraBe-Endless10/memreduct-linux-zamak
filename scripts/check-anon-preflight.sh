#!/usr/bin/env bash
# Read-only anon/ZRAM runtime preflight.  It never writes sysfs, procfs,
# swap or cgroup files and never installs anything.  Missing or unreadable
# telemetry is reported as unknown and keeps anon_runtime_ready fail-closed.
set -u

root="${ANON_PREFLIGHT_ROOT:-}"
if [[ -n "$root" && "$root" != "/" ]]; then
    root="${root%/}"
else
    root=""
fi

reserve_bytes=$((256 * 1024 * 1024))
min_room_bytes=$((16 * 1024 * 1024))
min_ratio_centi=120

printf 'anon_policy=opt_in\n'
printf 'anon_default=off\n'

cgroup_v2=unknown
if [[ -r "$root/sys/fs/cgroup/cgroup.controllers" ]]; then
    if grep -qw memory "$root/sys/fs/cgroup/cgroup.controllers" 2>/dev/null; then
        cgroup_v2=yes
    else
        cgroup_v2=no
    fi
fi

swap_status=unknown
swap_devices=0
disk_swap=unknown
if [[ -r "$root/proc/swaps" ]]; then
    swap_status=readable
    disk_swap=no
    while read -r dev type size used priority; do
        [[ -z "${dev:-}" || "$dev" == "Filename" ]] && continue
        swap_devices=$((swap_devices + 1))
        if [[ "$dev" != /dev/zram* ]]; then
            disk_swap=yes
        fi
    done < "$root/proc/swaps"
fi

zram_devices=0
zram_healthy=0
zram_unhealthy=0
zram_unknown=0
zram_swap_devices=0
room_logical=0
room_anon=0
room_physical=0

shopt -s nullglob
for dir in "$root"/sys/block/zram*; do
    [[ -d "$dir" ]] || continue
    zram_devices=$((zram_devices + 1))
    name="${dir##*/}"
    disksize="$(cat "$dir/disksize" 2>/dev/null || true)"
    mm_stat="$(cat "$dir/mm_stat" 2>/dev/null || true)"
    io_stat="$(cat "$dir/io_stat" 2>/dev/null || true)"
    if [[ ! "$disksize" =~ ^[0-9]+$ ]]; then
        zram_unknown=$((zram_unknown + 1))
        continue
    fi
    read -r orig compr used limit max_used _rest_mm <<<"$mm_stat"
    read -r failed_reads failed_writes invalid_io notify_free _rest_io <<<"$io_stat"
    if [[ ! "$orig" =~ ^[0-9]+$ || ! "$compr" =~ ^[0-9]+$ ||
          ! "$used" =~ ^[0-9]+$ || ! "$limit" =~ ^[0-9]+$ ||
          ! "$max_used" =~ ^[0-9]+$ ||
          ! "$failed_reads" =~ ^[0-9]+$ ||
          ! "$failed_writes" =~ ^[0-9]+$ ||
          ! "$invalid_io" =~ ^[0-9]+$ ||
          ! "$notify_free" =~ ^[0-9]+$ ]]; then
        zram_unknown=$((zram_unknown + 1))
        continue
    fi
    if (( disksize <= 0 || failed_reads > 0 )); then
        zram_unhealthy=$((zram_unhealthy + 1))
        continue
    fi
    zram_healthy=$((zram_healthy + 1))
    if ! grep -Eq "/dev/${name}([[:space:]]|$)" "$root/proc/swaps" 2>/dev/null; then
        continue
    fi
    zram_swap_devices=$((zram_swap_devices + 1))
    ratio_centi=0
    if (( orig > 0 && compr > 0 )); then
        ratio_centi=$((orig * 100 / compr))
        if (( ratio_centi > 100000 )); then ratio_centi=100000; fi
    fi
    if (( ratio_centi > 0 && ratio_centi < min_ratio_centi )); then
        continue
    fi
    logical=0
    if (( disksize > orig )); then logical=$((disksize - orig)); fi
    (( logical > room_logical )) && room_logical=$logical
    if (( limit > 0 )); then
        physical=0
        if (( limit > used )); then physical=$((limit - used)); fi
        if (( physical > reserve_bytes )); then
            physical=$((physical - reserve_bytes))
        else
            physical=0
        fi
        room_physical=$((room_physical + physical))
        if (( orig > 0 && compr > 0 )); then
            anon=$((physical * ratio_centi / 100))
        else
            anon=$physical
        fi
        if (( anon > logical )); then anon=$logical; fi
        (( anon > room_anon )) && room_anon=$anon
    else
        (( logical > room_anon )) && room_anon=$logical
    fi
done
shopt -u nullglob

ready=unknown
if [[ "$cgroup_v2" == "no" ]]; then
    ready=no
elif [[ "$cgroup_v2" == "yes" && "$swap_status" == "readable" &&
        "$zram_unknown" -eq 0 ]]; then
    if (( zram_unhealthy > 0 )); then
        ready=no
    elif (( zram_healthy > 0 && zram_swap_devices > 0 &&
            room_anon >= min_room_bytes )); then
        ready=yes
    else
        ready=no
    fi
fi

printf 'cgroup_v2=%s\n' "$cgroup_v2"
printf 'swap_status=%s\n' "$swap_status"
printf 'swap_devices=%d\n' "$swap_devices"
printf 'disk_swap=%s\n' "$disk_swap"
printf 'zram_devices=%d\n' "$zram_devices"
printf 'zram_healthy_devices=%d\n' "$zram_healthy"
printf 'zram_unhealthy_devices=%d\n' "$zram_unhealthy"
printf 'zram_unknown_devices=%d\n' "$zram_unknown"
printf 'zram_swap_devices=%d\n' "$zram_swap_devices"
printf 'zram_room_logical_bytes=%d\n' "$room_logical"
printf 'zram_room_anon_bytes=%d\n' "$room_anon"
printf 'zram_room_physical_bytes=%d\n' "$room_physical"
printf 'anon_runtime_ready=%s\n' "$ready"
printf 'install=not_run\n'

[[ "$ready" == "yes" ]]
