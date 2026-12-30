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
room_physical=-1

shopt -s nullglob
for dir in "$root"/sys/block/zram*; do
    [[ -d "$dir" ]] || continue
    zram_devices=$((zram_devices + 1))
    name="${dir##*/}"
    disksize="$(cat "$dir/disksize" 2>/dev/null || true)"
    mm_stat="$(cat "$dir/mm_stat" 2>/dev/null || true)"
    io_stat="$(cat "$dir/io_stat" 2>/dev/null || true)"
    if [[ ! "$disksize" =~ ^[0-9]+$ ]] || [[ -z "$mm_stat" || -z "$io_stat" ]]; then
        zram_unknown=$((zram_unknown + 1))
        continue
    fi
    read -r failed_reads failed_writes _rest <<<"$io_stat"
    if [[ ! "$failed_reads" =~ ^[0-9]+$ || ! "$failed_writes" =~ ^[0-9]+$ ]]; then
        zram_unknown=$((zram_unknown + 1))
        continue
    fi
    if (( disksize <= 0 || failed_reads > 0 )); then
        zram_unhealthy=$((zram_unhealthy + 1))
        continue
    fi
    zram_healthy=$((zram_healthy + 1))
    if grep -q "/dev/$name" "$root/proc/swaps" 2>/dev/null; then
        zram_swap_devices=$((zram_swap_devices + 1))
        read -r orig compr used limit _rest2 <<<"$mm_stat"
        if [[ "$orig" =~ ^[0-9]+$ && "$disksize" -gt "$orig" ]]; then
            logical=$((disksize - orig))
            (( logical > room_logical )) && room_logical=$logical
        fi
        if [[ "$limit" =~ ^[0-9]+$ && "$used" =~ ^[0-9]+$ && "$limit" -gt "$used" ]]; then
            physical=$((limit - used))
            (( physical > room_physical )) && room_physical=$physical
        fi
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
    elif (( zram_healthy > 0 && zram_swap_devices > 0 )); then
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
printf 'zram_room_physical_bytes=%d\n' "$room_physical"
printf 'anon_runtime_ready=%s\n' "$ready"
printf 'install=not_run\n'

[[ "$ready" == "yes" ]]
