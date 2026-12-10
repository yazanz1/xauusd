"""Pure live-entry filter helpers (no I/O).

MINTP / FAR / ATR15 mid-band / RANGEV decisions used by open_signal.
"""

from __future__ import annotations

from typing import Any


def _f(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def tp_dist(trade: dict[str, Any]) -> float | None:
    """abs(tp − entry) from the Pine journal row."""
    entry = _f(trade.get("entry"))
    tp = _f(trade.get("tp"))
    if entry is None or tp is None:
        return None
    return abs(tp - entry)


def far_dist(trade: dict[str, Any]) -> float | None:
    """Signed distance from broken_level toward the trade: d*(entry − broken_level).

    d = +1 long, −1 short. Positive means price moved away from the level in
    the trade direction (farther from the break).
    """
    entry = _f(trade.get("entry"))
    level = _f(trade.get("broken_level"))
    direction = (trade.get("direction") or "").strip().lower()
    if entry is None or level is None or direction not in ("long", "short"):
        return None
    d = 1.0 if direction == "long" else -1.0
    return d * (entry - level)


def is_far(
    color: str | None,
    dist: float | None,
    colors: set[str] | list[str] | tuple[str, ...],
    max_usd: float,
) -> bool | None:
    """True when dist > max_usd for a watched color; None if color/dist N/A."""
    col = (color or "").strip().lower()
    watched = {c.strip().lower() for c in colors if str(c).strip()}
    if col not in watched:
        return None
    if dist is None:
        return None
    return dist > float(max_usd)


def is_mintp(tp_distance: float | None, usd: float) -> bool | None:
    """True when tp_dist <= usd (too small a TP)."""
    if tp_distance is None:
        return None
    return float(tp_distance) <= float(usd)


def is_atr_mid(atr: float | None, lo: float, hi: float) -> bool | None:
    """True when lo < atr <= hi (mid ATR band)."""
    if atr is None:
        return None
    a = float(atr)
    return float(lo) < a <= float(hi)


def range_ratio(sofar: float | None, v: float | None) -> float | None:
    """range so far / V. None if either is missing or V <= 0."""
    if sofar is None or v is None:
        return None
    v_f = float(v)
    if v_f <= 0:
        return None
    return float(sofar) / v_f


def is_rangev(ratio: float | None, lo: float, hi: float) -> bool | None:
    """True when lo <= ratio < hi (lo included, hi excluded). None if ratio is None."""
    if ratio is None:
        return None
    return float(lo) <= float(ratio) < float(hi)


def pos_in_range(
    price: float | None,
    low: float | None,
    high: float | None,
) -> float | None:
    """(price − low) / (high − low): 0 at the low, 1 at the high. None if the range is 0."""
    if price is None or low is None or high is None:
        return None
    rng = float(high) - float(low)
    if rng <= 0:
        return None
    return (float(price) - float(low)) / rng
