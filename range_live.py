"""Live daily-range cache from MT5 (broker server day) for `range_live` rows and RANGEV.

Daily part:    V = min(Wilder ATR(14), ADR(14)) on closed D1 bars before today.
Intraday part: incremental M1 cache of the current server day — high / low,
               overnight range (ON) and first New York hour range (IB).

All public datetimes are UTC-aware. Broker bar.time is server clock and is
converted exactly like atr15.refresh(). Nothing here raises: every MT5 call is
wrapped, the exception is logged and the caller gets None.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any

import atr15
import filters_live

log = logging.getLogger("xaubot.range_live")

M1 = timedelta(minutes=1)
_PERIOD = 14
_MIN_D1_BARS = _PERIOD + 1
# MetaTrader5.TIMEFRAME_M1 / TIMEFRAME_D1
_TF_M1 = 1
_TF_D1 = 16408
# Calendar days of D1 history to load. 70 days = ~50 bars (spec: load >= 40 bars).
_D1_LOOKBACK_DAYS = 70
# D1 bars with high - low <= this are ignored (Sunday stub).
_STUB_RANGE = 1.0
# A minute whose bar has not arrived is treated as empty only this long after it closed.
_LATE_BAR_GRACE = timedelta(seconds=20)
# Server minute-of-day. 16:30 server = 09:30 New York, 17:30 server = 10:30 New York.
ON_END_MIN = 990
IB_END_MIN = 1050
# No range_live row if the last closed M1 bar is older than this (market closed / stale).
RANGE_STALE_MIN = int(os.getenv("RANGE_STALE_MIN", "10"))


@dataclass
class _Daily:
    day: date
    atr_d: float | None
    adr_d: float | None
    v: float | None


@dataclass
class _Intraday:
    day: date | None = None
    day_open: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    last_close: float | None = None
    last_bar_utc: datetime | None = None
    on_high: float | None = None
    on_low: float | None = None
    ib_high: float | None = None
    ib_low: float | None = None
    # Every M1 bar of the day that closed at or before this time is in `bars`.
    covered_until: datetime | None = None
    # (bar_close_utc, running_high, running_low), oldest first.
    bars: list[tuple[datetime, float, float]] = field(default_factory=list)


_offset: timedelta | None = None
_daily: _Daily | None = None
_intra = _Intraday()
# last_bar_utc of the last snapshot that was returned (skip write when unchanged).
_last_emitted_bar_utc: datetime | None = None
# True while snapshot is skipping writes because there is no fresh M1 bar.
_stale: bool = False


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def reset() -> None:
    """Drop every cache (tests / server offset change)."""
    global _offset, _daily, _intra, _last_emitted_bar_utc, _stale
    _offset = None
    _daily = None
    _intra = _Intraday()
    _last_emitted_bar_utc = None
    _stale = False


def _resolve_offset(mt5: Any, symbol: str) -> timedelta | None:
    """Server clock minus UTC. Falls back to the last good value; None if never known."""
    global _offset, _daily, _intra, _last_emitted_bar_utc
    off: Any = None
    try:
        off = mt5.server_utc_offset(symbol)
    except Exception:
        log.exception("range_live: server_utc_offset failed")
    if not isinstance(off, timedelta):
        return _offset
    if _offset is not None and off != _offset:
        # Bars were bucketed with the old offset — rebuild both caches.
        log.info("range_live: server offset changed %s -> %s, caches reset", _offset, off)
        _daily = None
        _intra = _Intraday()
        _last_emitted_bar_utc = None
    _offset = off
    return off


def server_day(dt_utc: datetime, offset: timedelta | None = None) -> date | None:
    """Broker server date of a UTC time. None while the server offset is unknown."""
    off = offset if offset is not None else _offset
    if off is None:
        return None
    return (_aware_utc(dt_utc) + off).date()


def server_minute(dt_utc: datetime, offset: timedelta | None = None) -> int | None:
    """Server minute-of-day (0..1439) of a UTC time. None while the offset is unknown."""
    off = offset if offset is not None else _offset
    if off is None:
        return None
    srv = _aware_utc(dt_utc) + off
    return srv.hour * 60 + srv.minute


def compute_v(
    bars: list[tuple[float, float, float]],
) -> tuple[float | None, float | None, float | None]:
    """(atr_d, adr_d, v) from closed D1 bars (high, low, close), oldest first.

    Bars with high - low <= 1.0 are ignored. atr_d = Wilder ATR(14) on True Range
    at the last bar, adr_d = mean(high - low) of the last 14 bars, v = min of both.
    (None, None, None) with fewer than 15 usable bars.
    """
    used = [(h, l, c) for h, l, c in bars if (h - l) > _STUB_RANGE]
    if len(used) < _MIN_D1_BARS:
        return None, None, None
    highs = [b[0] for b in used]
    lows = [b[1] for b in used]
    closes = [b[2] for b in used]
    atr_d = atr15.wilder_atr(atr15.true_ranges(highs, lows, closes), period=_PERIOD)[-1]
    if atr_d is None:
        return None, None, None
    adr_d = sum(h - l for h, l in zip(highs[-_PERIOD:], lows[-_PERIOD:])) / _PERIOD
    return float(atr_d), float(adr_d), float(min(atr_d, adr_d))


def _refresh_daily(mt5: Any, symbol: str, now_utc: datetime | None) -> float | None:
    global _daily
    now = _aware_utc(now_utc or datetime.now(timezone.utc))
    off = _resolve_offset(mt5, symbol)
    if off is None:
        log.warning("range_live.refresh_daily: server offset unknown — skipped")
        return None
    today = (now + off).date()
    rates = mt5.copy_rates(symbol, _TF_D1, now - timedelta(days=_D1_LOOKBACK_DAYS), now)
    by_day: dict[date, tuple[float, float, float]] = {}
    for r in list(rates) if rates is not None else []:
        # MT5 bar.time is broker-server clock (unix-shaped).
        open_utc = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc) - off
        bar_day = (open_utc + off).date()
        # Closed bars only: days before today.
        if bar_day >= today:
            continue
        by_day[bar_day] = (float(r["high"]), float(r["low"]), float(r["close"]))
    days = sorted(by_day)
    usable = sum(1 for d in days if (by_day[d][0] - by_day[d][1]) > _STUB_RANGE)
    atr_d, adr_d, v_ = compute_v([by_day[d] for d in days])
    _daily = _Daily(day=today, atr_d=atr_d, adr_d=adr_d, v=v_)
    if v_ is None:
        log.warning(
            "range_live.refresh_daily: only %s closed D1 bars (need %s) — v=None",
            usable,
            _MIN_D1_BARS,
        )
        return None
    log.info(
        "range_live.refresh_daily day=%s d1_bars=%s last_d1=%s atr_d=%.3f adr_d=%.3f v=%.3f",
        today.isoformat(),
        usable,
        days[-1].isoformat(),
        atr_d,
        adr_d,
        v_,
    )
    return v_


def refresh_daily(mt5: Any, symbol: str, now_utc: datetime | None = None) -> float | None:
    """Load closed D1 bars and cache (server_day, atr_d, adr_d, v). Returns v or None."""
    try:
        return _refresh_daily(mt5, symbol, now_utc)
    except Exception:
        log.exception("range_live.refresh_daily failed")
        return None


def needs_daily_refresh(now_utc: datetime | None = None) -> bool:
    """True when V is missing or was computed for another server day (cache only)."""
    today = server_day(now_utc or datetime.now(timezone.utc))
    return today is None or _daily is None or _daily.day != today or _daily.v is None


def _refresh_intraday(mt5: Any, symbol: str, now_utc: datetime | None) -> int | None:
    global _intra
    now = _aware_utc(now_utc or datetime.now(timezone.utc))
    off = _resolve_offset(mt5, symbol)
    if off is None:
        log.warning("range_live.refresh_intraday: server offset unknown — skipped")
        return None
    day = (now + off).date()
    if _intra.day != day:
        _intra = _Intraday(day=day)
        log.info("range_live: server day %s — intraday cache reset", day.isoformat())
    st = _intra

    # A bar is closed when open + 1 min <= now, i.e. its close is <= this minute.
    closed_until = now.replace(second=0, microsecond=0)
    day_start = datetime.combine(day, dtime.min, tzinfo=timezone.utc) - off
    start = (st.last_bar_utc + M1) if st.last_bar_utc is not None else day_start

    added = 0
    if start + M1 <= closed_until:
        rates = mt5.copy_rates(symbol, _TF_M1, start, now)
        fresh: list[tuple[datetime, float, float, float, float]] = []
        for r in list(rates) if rates is not None else []:
            # MT5 bar.time is broker-server clock (unix-shaped).
            open_utc = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc) - off
            open_utc = open_utc.astimezone(timezone.utc)
            # Keep bars from `start` (>= server-day start) that are closed by now:
            # drops already cached, previous-day and forming / future bars.
            if open_utc < start or open_utc + M1 > now:
                continue
            fresh.append(
                (
                    open_utc,
                    float(r["open"]),
                    float(r["high"]),
                    float(r["low"]),
                    float(r["close"]),
                )
            )
        fresh.sort(key=lambda b: b[0])
        for open_utc, o, h, l, c in fresh:
            if st.last_bar_utc is not None and open_utc <= st.last_bar_utc:
                continue
            if st.day_open is None:
                st.day_open = o
            st.day_high = h if st.day_high is None else max(st.day_high, h)
            st.day_low = l if st.day_low is None else min(st.day_low, l)
            st.last_close = c
            st.last_bar_utc = open_utc
            srv = open_utc + off
            minute = srv.hour * 60 + srv.minute
            if minute < ON_END_MIN:
                st.on_high = h if st.on_high is None else max(st.on_high, h)
                st.on_low = l if st.on_low is None else min(st.on_low, l)
            elif minute < IB_END_MIN:
                st.ib_high = h if st.ib_high is None else max(st.ib_high, h)
                st.ib_low = l if st.ib_low is None else min(st.ib_low, l)
            st.bars.append((open_utc + M1, st.day_high, st.day_low))
            added += 1

    # Claim coverage only up to the data actually received.
    covered: datetime | None
    if st.last_bar_utc is not None and st.last_bar_utc + M1 >= closed_until:
        # The last closed minute's bar arrived.
        covered = closed_until
    elif now >= closed_until + _LATE_BAR_GRACE:
        # The bar is late or the minute had no ticks.
        covered = closed_until
    elif st.last_bar_utc is not None:
        # Do not claim the missing minute yet.
        covered = st.last_bar_utc + M1
    else:
        covered = None
    if covered is not None and (st.covered_until is None or covered > st.covered_until):
        st.covered_until = covered
    log.debug(
        "range_live.refresh_intraday day=%s new=%s bars=%s high=%s low=%s last_bar=%s",
        day.isoformat(),
        added,
        len(st.bars),
        st.day_high,
        st.day_low,
        st.last_bar_utc.isoformat() if st.last_bar_utc else None,
    )
    return added


def refresh_intraday(mt5: Any, symbol: str, now_utc: datetime | None = None) -> int | None:
    """Pull closed M1 bars newer than the cache for the current server day.

    Returns the number of bars added, or None if the refresh failed.
    The cache resets when the server day changes.
    """
    try:
        return _refresh_intraday(mt5, symbol, now_utc)
    except Exception:
        log.exception("range_live.refresh_intraday failed")
        return None


def extremes_until(cutoff_utc: datetime | None) -> tuple[float, float] | None:
    """(high, low) over the day's M1 bars whose close <= cutoff_utc. Cache only.

    None if the cache does not reach cutoff_utc yet, or holds no bar that early.
    """
    if cutoff_utc is None:
        return None
    st = _intra
    cutoff = _aware_utc(cutoff_utc)
    if st.covered_until is None or cutoff > st.covered_until:
        return None
    for close_utc, high, low in reversed(st.bars):
        if close_utc <= cutoff:
            return high, low
    return None


def on_ib_until(cutoff_utc: datetime | None) -> tuple[float | None, float | None]:
    """(ON range, IB range) as known at cutoff_utc. Cache only.

    ON = bars before 16:30 server that closed by the cut-off.
    IB = bars 16:30–17:29 server; None while the cut-off is before 17:30 server.
    """
    ext = extremes_until(cutoff_utc)
    minute = server_minute(cutoff_utc) if cutoff_utc is not None else None
    if ext is None or minute is None:
        return None, None
    st = _intra
    if minute <= ON_END_MIN:
        # Every bar closed by the cut-off opened before 16:30 server.
        on_range: float | None = ext[0] - ext[1]
    elif st.on_high is not None and st.on_low is not None:
        on_range = st.on_high - st.on_low
    else:
        on_range = None
    ib_range: float | None = None
    if minute >= IB_END_MIN and st.ib_high is not None and st.ib_low is not None:
        ib_range = st.ib_high - st.ib_low
    return on_range, ib_range


def current_day() -> date | None:
    """Server day of the intraday cache."""
    return _intra.day


def daily() -> tuple[float | None, float | None, float | None]:
    """(atr_d, adr_d, v) — only when computed for the intraday cache's server day."""
    if _daily is None or _intra.day is None or _daily.day != _intra.day:
        return None, None, None
    return _daily.atr_d, _daily.adr_d, _daily.v


def v() -> float | None:
    """V = min(atr_d, adr_d) for the current server day, or None."""
    return daily()[2]


def _r3(value: float | None) -> float | None:
    return round(float(value), 3) if value is not None else None


def _r4(value: float | None) -> float | None:
    return round(float(value), 4) if value is not None else None


def _snapshot(mt5: Any, symbol: str, now_utc: datetime | None) -> dict[str, Any] | None:
    global _last_emitted_bar_utc, _stale
    now = _aware_utc(now_utc or datetime.now(timezone.utc))
    ts = now.replace(second=0, microsecond=0)
    if _intra.covered_until is None or _intra.covered_until < ts:
        refresh_intraday(mt5, symbol, now)
    st = _intra
    if st.covered_until is None or st.covered_until < ts:
        return None
    if st.day is None or st.day_high is None or st.day_low is None or st.last_bar_utc is None:
        return None
    # Direct guard: never write a row without a fresh closed M1 bar (weekend / daily break).
    last_close = st.last_bar_utc + M1
    stale_age = now - last_close
    if stale_age > timedelta(minutes=RANGE_STALE_MIN):
        if not _stale:
            n = int(stale_age.total_seconds() // 60)
            log.info(
                "range_live: no fresh M1 bar for %s min (last_bar=%sZ) — market closed/stale, not writing",
                n,
                st.last_bar_utc.strftime("%H:%M"),
            )
            _stale = True
        return None
    if _stale:
        log.info(
            "range_live: fresh bars again (last_bar=%sZ) — writing resumed",
            st.last_bar_utc.strftime("%H:%M"),
        )
        _stale = False
    # No new closed M1 bar since the last returned row → nothing to write.
    if _last_emitted_bar_utc is not None and st.last_bar_utc == _last_emitted_bar_utc:
        return None

    sofar = st.day_high - st.day_low
    atr_d, adr_d, v_ = daily()
    minute = server_minute(now)
    on_range = (
        st.on_high - st.on_low if st.on_high is not None and st.on_low is not None else None
    )
    ib_range = None
    if (
        minute is not None
        and minute >= IB_END_MIN
        and st.ib_high is not None
        and st.ib_low is not None
    ):
        ib_range = st.ib_high - st.ib_low
    _last_emitted_bar_utc = st.last_bar_utc
    return {
        "ts": ts.isoformat(),
        "server_day": st.day.isoformat(),
        "last_bar_utc": st.last_bar_utc.isoformat(),
        "day_open": _r3(st.day_open),
        "day_high": _r3(st.day_high),
        "day_low": _r3(st.day_low),
        "last_price": _r3(st.last_close),
        "range_sofar": _r3(sofar),
        "pos_in_range": _r4(filters_live.pos_in_range(st.last_close, st.day_low, st.day_high)),
        "v": _r3(v_),
        "atr_d": _r3(atr_d),
        "adr_d": _r3(adr_d),
        "range_ratio": _r4(filters_live.range_ratio(sofar, v_)),
        "on_range": _r3(on_range),
        "ib_range": _r3(ib_range),
        "atr15": _r3(atr15.get(now)),
    }


def snapshot(mt5: Any, symbol: str, now_utc: datetime | None = None) -> dict[str, Any] | None:
    """One `range_live` row for the minute of now_utc (JSON-ready values).

    Refreshes the intraday cache first if it does not reach this minute.
    None when the cache is not current or the server day has no closed bar yet.
    """
    try:
        return _snapshot(mt5, symbol, now_utc)
    except Exception:
        log.exception("range_live.snapshot failed")
        return None
