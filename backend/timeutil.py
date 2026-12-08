"""Timestamp helpers. All internal comparisons use epoch seconds (float, UTC)."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional


def now() -> float:
    return time.time()


def to_epoch(value: Any) -> Optional[float]:
    """Parse ISO-8601 strings, datetimes and epoch seconds/milliseconds/nanoseconds."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if v > 1e17:  # nanoseconds
            return v / 1e9
        if v > 1e14:  # microseconds
            return v / 1e6
        if v > 1e11:  # milliseconds
            return v / 1e3
        return v
    if isinstance(value, str):
        s = value.strip()
        try:
            return to_epoch(float(s))
        except ValueError:
            pass
        if s.endswith("Z") or s.endswith("z"):
            s = s[:-1] + "+00:00"
        # Python 3.9 fromisoformat only handles 3 or 6 fractional digits.
        if "." in s:
            head, _, rest = s.partition(".")
            frac = ""
            i = 0
            while i < len(rest) and rest[i].isdigit():
                frac += rest[i]
                i += 1
            tz = rest[i:]
            frac = (frac + "000000")[:6]
            s = f"{head}.{frac}{tz}"
        s = s.replace(" ", "T", 1) if "T" not in s else s
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def to_iso(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
