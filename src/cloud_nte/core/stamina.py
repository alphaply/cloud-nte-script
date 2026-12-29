"""Natural stamina recovery at the time of a balance observation."""

from datetime import datetime
from zoneinfo import ZoneInfo

STAMINA_REGEN_SECONDS = 360
DEFAULT_STAMINA_CAPACITY = 360


def stamina_debit_matches(before: int, after: int, cost: int) -> bool:
    """A confirmed reward may overlap up to eight points of regeneration."""
    return min(before, after) >= 0 and max(0, cost - 8) <= before - after <= cost


def stamina_recovery_info(value, capacity, observed_at, tz):
    capacity = capacity if type(capacity) is int and 0 < capacity <= 3000 else DEFAULT_STAMINA_CAPACITY
    if type(value) is not int or not 0 <= value <= 3000:
        return None
    seconds = max(0, capacity - value) * STAMINA_REGEN_SECONDS
    full_at = None
    if isinstance(observed_at, (int, float)):
        try:
            zone = ZoneInfo(tz) if isinstance(tz, str) else tz
            full_at = datetime.fromtimestamp(observed_at + seconds, zone)
        except (ValueError, OverflowError, OSError):
            pass
    hours, minutes = divmod(seconds // 60, 60)
    duration = (f"{hours} 小时 " if hours else "") + f"{minutes} 分"
    label = f"约 {duration}" if seconds else "已回满"
    if seconds and full_at:
        label += f"（预计 {full_at:%m-%d %H:%M} 回满）"
    return {
        "value": value, "capacity": capacity, "observed_at": observed_at,
        "recovery_seconds": seconds,
        "full_at": full_at.isoformat(timespec="seconds") if full_at else None,
        "label": label,
    }
