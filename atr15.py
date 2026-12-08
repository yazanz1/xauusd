"""M15 Wilder ATR(14) cache for live filters (UTC bar times)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

log = logging.getLogger("xaubot.atr15")

M15 = timedelta(minutes=15)
_PERIOD = 14
# MetaTrader5.TIMEFRAME_M15
_TF_M15 = 15

# bar_open_time_utc (aware) -> atr at that bar's close
_cache: dict[datetime, float] = {}
_last_refresh_bar_open: datetime | None = None
_last_closed_bar_open: datetime | None = None


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def m15_open_floor(now: datetime | None = None) -> datetime:
    """UTC open time of the M15 bar that contains `now` (forming bar)."""
    now_u = _aware_utc(now or datetime.now(timezone.utc))
    minute = (now_u.minute // 15) * 15
    return now_u.replace(minute=minute, second=0, microsecond=0)


def true_ranges(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    out: list[float] = []
    prev_c: float | None = None
    for h, l, c in zip(highs, lows, closes):
        if prev_c is None:
            out.append(h - l)
        else:
            out.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
        prev_c = c
    return out


def wilder_atr(trs: list[float], period: int = _PERIOD) -> list[float | None]:
    """Wilder ATR via ewm(alpha=1/period, adjust=False).

    Returns one value per TR input; early values before a full seed are None
    until index period-1 (SMA seed), then Wilder recursive.
    """
    n = len(trs)
    out: list[float | None] = [None] * n
    if n < period or period <= 0:
        return out
    # Seed = SMA of first `period` TRs (standard Wilder).
    seed = sum(trs[:period]) / period
    out[period - 1] = seed
    atr = seed
    alpha = 1.0 / period
    for i in range(period, n):
        atr = atr + alpha * (trs[i] - atr)
        out[i] = atr
    return out


def compute_atr_series(
    opens_utc: list[datetime],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    *,
    period: int = _PERIOD,
) -> dict[datetime, float]:
    """Map bar open UTC → Wilder ATR at that bar (after it closes)."""
    trs = true_ranges(highs, lows, closes)
    atrs = wilder_atr(trs, period=period)
    out: dict[datetime, float] = {}
    for t, a in zip(opens_utc, atrs):
        if a is None:
            continue
        out[_aware_utc(t)] = float(a)
    return out


def refresh(mt5: Any, symbol: str, *, bars: int = 300) -> int:
    """Load closed M15 bars and rebuild the ATR cache. Returns bars used."""
    global _cache, _last_refresh_bar_open, _last_closed_bar_open
    now = datetime.now(timezone.utc)
    forming = m15_open_floor(now)
    # Closed bars only: end just before the forming bar open.
    end = forming
    start = end - M15 * max(bars + _PERIOD + 5, 50)
    try:
        rates = mt5.copy_rates(symbol, _TF_M15, start, end)
    except Exception:
        log.exception("atr15.refresh copy_rates failed")
        return 0
    if not rates:
        log.warning("atr15.refresh: no M15 rates")
        return 0

    off = timedelta(0)
    try:
        off = mt5.server_utc_offset(symbol)
    except Exception:
        log.debug("atr15.refresh: server_utc_offset failed", exc_info=True)

    opens: list[datetime] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    for r in rates:
        # MT5 bar.time is broker-server clock (unix-shaped).
        open_utc = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc) - off
        open_utc = open_utc.astimezone(timezone.utc)
        # Drop forming / future bars.
        if open_utc >= forming:
            continue
        opens.append(open_utc)
        highs.append(float(r["high"]))
        lows.append(float(r["low"]))
        closes.append(float(r["close"]))

    if len(opens) < _PERIOD:
        log.warning("atr15.refresh: only %s closed bars (need %s)", len(opens), _PERIOD)
        return 0

    _cache = compute_atr_series(opens, highs, lows, closes)
    _last_refresh_bar_open = forming
    _last_closed_bar_open = opens[-1] if opens else None
    log.info(
        "atr15.refresh bars=%s cache=%s last_closed=%s",
        len(opens),
        len(_cache),
        _last_closed_bar_open.isoformat() if _last_closed_bar_open else None,
    )
    return len(opens)


def needs_refresh(now: datetime | None = None) -> bool:
    """True when a new M15 bar has opened since the last refresh."""
    forming = m15_open_floor(now)
    return _last_refresh_bar_open is None or forming > _last_refresh_bar_open


def get(entry_time_utc: datetime | None) -> float | None:
    """ATR of the last M15 bar whose close time <= entry_time_utc."""
    if entry_time_utc is None:
        return None
    if not _cache:
        return None
    entry = _aware_utc(entry_time_utc)
    best_t: datetime | None = None
    best_a: float | None = None
    for open_t, atr in _cache.items():
        close_t = open_t + M15
        if close_t <= entry and (best_t is None or open_t > best_t):
            best_t = open_t
            best_a = atr
    return best_a


def cache_size() -> int:
    return len(_cache)
