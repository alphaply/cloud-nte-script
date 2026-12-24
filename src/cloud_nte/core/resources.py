"""Resource budgets shared by the execution settings and game workers."""

import os
from pathlib import Path


def read_limit(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def available_cpus(count, read=read_limit):
    try:
        count = min(count, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        pass
    quota = read("/sys/fs/cgroup/cpu.max").split()
    if not quota:
        quota = [read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"),
                 read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")]
    if len(quota) == 2 and all(s.isdigit() and int(s) > 0 for s in quota):
        count = min(count, int(quota[0]) / int(quota[1]))
    return count


def cgroup_memory(read=read_limit):
    """Current bytes and hard limit, independent of shared process RSS."""
    used = read("/sys/fs/cgroup/memory.current") or read("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    limit = read("/sys/fs/cgroup/memory.max") or read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    if not used.isdigit():
        return None, None
    # v1 uses a large sentinel for unlimited memory, v2 writes 'max'.
    return int(used), int(limit) if limit.isdigit() and 0 < int(limit) < 2**60 else None
