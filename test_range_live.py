"""Unit tests for range_live (daily V, intraday cache, ON / IB) and RANGEV wiring in bot.py.

No live MT5 / Supabase: FakeMT5 serves bars with MT5 semantics (bar `time` is
broker-server clock in unix shape, copy_rates takes real UTC and shifts the window).
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import atr15
import bot
import range_live
from mt5_client import TradeResult

UTC = timezone.utc
TF_M1 = 1
TF_D1 = 16408
DAY = date(2026, 12, 10)  # server day used by the intraday tests

RANGE_LIVE_COLUMNS = [
    "ts",
    "server_day",
    "last_bar_utc",
    "day_open",
    "day_high",
    "day_low",
    "last_price",
    "range_sofar",
    "pos_in_range",
    "v",
    "atr_d",
    "adr_d",
    "range_ratio",
    "on_range",
    "ib_range",
    "atr15",
]


def srv_unix(day: date, hour: int = 0, minute: int = 0) -> int:
    """Server wall clock as MT5 stores it: unix-shaped, no real timezone."""
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC).timestamp())


def srv_to_utc(day: date, hour: int, minute: int, off_hours: int, second: int = 0) -> datetime:
    """Real UTC time of a server wall-clock time."""
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=UTC) - timedelta(
        hours=off_hours
    )


def m1(day: date, hour: int, minute: int, high: float, low: float, o=None, c=None) -> dict:
    return {
        "time": srv_unix(day, hour, minute),
        "open": float(o if o is not None else low),
        "high": float(high),
        "low": float(low),
        "close": float(c if c is not None else high),
    }


def d1(day: date, high: float, low: float, close: float) -> dict:
    return {"time": srv_unix(day), "open": close, "high": high, "low": low, "close": close}


class FakeMT5:
    def __init__(self, off_hours: int, *, d1_bars=(), m1_bars=(), ignore_window=False):
        self.off = timedelta(hours=off_hours)
        self.d1_bars = list(d1_bars)
        self.m1_bars = list(m1_bars)
        self.ignore_window = ignore_window
        self.fail = False
        self.events: list[str] = []
        self.calls: list[tuple[int, datetime, datetime]] = []

    def server_utc_offset(self, symbol: str) -> timedelta:
        self.events.append("server_utc_offset")
        if self.fail:
            raise RuntimeError("mt5 down")
        return self.off

    def copy_rates(self, symbol, timeframe, date_from, date_to, *, as_server_clock=False):
        self.events.append("copy_rates")
        if self.fail:
            raise RuntimeError("mt5 down")
        self.calls.append((timeframe, date_from, date_to))
        src = self.d1_bars if timeframe == TF_D1 else self.m1_bars
        if self.ignore_window:
            return list(src)
        lo = int((date_from + self.off).timestamp())
        hi = int((date_to + self.off).timestamp())
        return [b for b in src if lo <= b["time"] <= hi]


@pytest.fixture(autouse=True)
def _clean_state():
    range_live.reset()
    bot._range_last_ts = None
    saved_atr = atr15._cache
    atr15._cache = {}
    yield
    range_live.reset()
    bot._range_last_ts = None
    atr15._cache = saved_atr


# ---------------------------------------------------------------- daily part / V


def flat_d1_series() -> list[tuple[float, float, float]]:
    """10 flat bars, one stub (high-low <= 1.0), 4 flat bars, one gap-up bar."""
    flat = (2010.0, 1990.0, 2000.0)  # range 20, TR 20
    stub = (2000.2, 1999.7, 2000.0)  # range 0.5 — must be ignored
    gap = (2050.0, 2030.0, 2040.0)  # range 20, TR = |2050 - 2000| = 50
    return [flat] * 10 + [stub] + [flat] * 4 + [gap]


def test_compute_v_hand_computed_ignores_stub():
    atr_d, adr_d, v = range_live.compute_v(flat_d1_series())
    # 15 usable bars: seed = SMA(14 TRs of 20) = 20, then 20 + (50 - 20) / 14.
    assert atr_d == pytest.approx(20.0 + 30.0 / 14.0, abs=1e-9)  # 22.142857
    # Last 14 usable bars all have high - low = 20.
    assert adr_d == pytest.approx(20.0, abs=1e-9)
    assert v == pytest.approx(20.0, abs=1e-9)


def test_compute_v_takes_atr_when_smaller():
    bars = [(2005.0, 1995.0, 2000.0)] * 14 + [(2015.0, 1985.0, 2000.0)] * 3
    atr_d, adr_d, v = range_live.compute_v(bars)
    # Seed 10, then three Wilder steps toward TR = 30.
    assert atr_d == pytest.approx(13.986880466472304, abs=1e-9)
    # (11 * 10 + 3 * 30) / 14
    assert adr_d == pytest.approx(200.0 / 14.0, abs=1e-9)
    assert v == atr_d


def test_compute_v_needs_15_usable_bars():
    assert range_live.compute_v([(2010.0, 1990.0, 2000.0)] * 14) == (None, None, None)
    # 15 bars but one is a stub → 14 usable.
    bars = [(2010.0, 1990.0, 2000.0)] * 14 + [(2000.2, 1999.7, 2000.0)]
    assert range_live.compute_v(bars) == (None, None, None)


def test_refresh_daily_closed_bars_before_server_today():
    series = flat_d1_series()
    today = date(2026, 12, 10)
    bars = [
        d1(today - timedelta(days=len(series) - i), *vals) for i, vals in enumerate(series)
    ]
    # Today's forming D1 bar must not be used.
    bars.append(d1(today, 3000.0, 1000.0, 2000.0))
    mt5 = FakeMT5(2, d1_bars=bars)
    # 22:30 UTC on 9.12 is already 00:30 on 10.12 server time (+2h): the 9.12 bar is closed.
    now = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)

    v = range_live.refresh_daily(mt5, "XAUUSD", now)

    assert v == pytest.approx(20.0, abs=1e-9)
    assert range_live._daily.day == today
    assert range_live._daily.atr_d == pytest.approx(20.0 + 30.0 / 14.0, abs=1e-9)
    assert range_live._daily.adr_d == pytest.approx(20.0, abs=1e-9)
    assert range_live.needs_daily_refresh(now) is False
    # Next server day starts at 22:00 UTC.
    assert range_live.needs_daily_refresh(datetime(2026, 12, 10, 22, 0, tzinfo=UTC)) is True


def test_refresh_daily_too_few_bars_warns(caplog):
    today = date(2026, 12, 10)
    bars = [d1(today - timedelta(days=i), 2010.0, 1990.0, 2000.0) for i in range(1, 15)]
    mt5 = FakeMT5(2, d1_bars=bars)
    now = srv_to_utc(today, 12, 0, 2)
    with caplog.at_level(logging.WARNING, logger="xaubot.range_live"):
        assert range_live.refresh_daily(mt5, "XAUUSD", now) is None
    assert any("only 14 closed D1 bars" in r.message for r in caplog.records)
    range_live.refresh_intraday(mt5, "XAUUSD", now)
    assert range_live.v() is None
    assert range_live.needs_daily_refresh(now) is True  # retried next housekeep


def test_v_is_none_when_daily_is_for_another_day():
    series = flat_d1_series()
    today = date(2026, 12, 10)
    bars = [
        d1(today - timedelta(days=len(series) - i), *vals) for i, vals in enumerate(series)
    ]
    mt5 = FakeMT5(2, d1_bars=bars, m1_bars=[m1(today + timedelta(days=1), 1, 0, 2010, 2000)])
    range_live.refresh_daily(mt5, "XAUUSD", srv_to_utc(today, 12, 0, 2))
    # Intraday cache moved to the next server day; the daily cache did not.
    range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(today + timedelta(days=1), 1, 5, 2))
    assert range_live.current_day() == today + timedelta(days=1)
    assert range_live.v() is None


# ---------------------------------------------------------------- server day boundary


def test_server_day_and_minute():
    off = timedelta(hours=2)
    assert range_live.server_day(datetime(2026, 12, 9, 21, 59, tzinfo=UTC), off) == date(2026, 12, 9)
    assert range_live.server_day(datetime(2026, 12, 9, 22, 0, tzinfo=UTC), off) == date(2026, 12, 10)
    assert range_live.server_minute(datetime(2026, 12, 9, 21, 59, tzinfo=UTC), off) == 1439
    assert range_live.server_minute(datetime(2026, 12, 9, 22, 0, tzinfo=UTC), off) == 0
    # Same UTC time, different broker offset → different server minute.
    t = datetime(2026, 12, 10, 14, 30, tzinfo=UTC)
    assert range_live.server_minute(t, timedelta(hours=2)) == range_live.ON_END_MIN  # 16:30
    assert range_live.server_minute(t, timedelta(hours=3)) == range_live.IB_END_MIN  # 17:30
    # Offset unknown (never refreshed) → None, not a guess.
    assert range_live.server_day(t) is None


@pytest.mark.parametrize("off_hours", [2, 3])
def test_bars_2359_and_0000_server_go_to_different_days(off_hours):
    prev = DAY - timedelta(days=1)
    bars = [
        m1(prev, 23, 58, 4990, 4980),
        m1(prev, 23, 59, 5000, 4985),  # belongs to the previous server day
        m1(DAY, 0, 0, 4012, 4003, o=4005, c=4010),
        m1(DAY, 0, 1, 4011, 4008),
    ]
    # ignore_window: range_live itself must drop the other-day bars.
    mt5 = FakeMT5(off_hours, m1_bars=bars, ignore_window=True)

    # 23:59:30 server on the previous day: only the 23:58 bar is closed.
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(prev, 23, 59, off_hours, 30)) == 1
    assert range_live.current_day() == prev
    assert range_live._intra.day_high == 4990

    # 00:00:10 server: new day, cache reset, the 00:00 bar is still forming.
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 0, 0, off_hours, 10)) == 0
    assert range_live.current_day() == DAY
    assert range_live._intra.bars == []
    assert range_live.snapshot(mt5, "XAUUSD", srv_to_utc(DAY, 0, 0, off_hours, 20)) is None

    # 00:01:05 server: the 00:00 bar is the first bar of the new day.
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 0, 1, off_hours, 5)) == 1
    st = range_live._intra
    assert (st.day_open, st.day_high, st.day_low, st.last_close) == (4005, 4012, 4003, 4010)
    assert st.last_bar_utc == srv_to_utc(DAY, 0, 0, off_hours)
    # First pull of a day starts at the server-day start.
    assert mt5.calls[-1][1] == srv_to_utc(DAY, 0, 0, off_hours)


# ---------------------------------------------------------------- extremes_until


def ten_bars() -> list[dict]:
    """10:00..10:09 server. Running high steps up; spike at 10:07; new low at 10:03."""
    highs = [4010, 4012, 4011, 4013, 4015, 4014, 4016, 4040, 4020, 4018]
    lows = [4000, 4004, 4003, 3995, 4006, 4007, 4008, 4010, 4012, 4011]
    return [m1(DAY, 10, i, highs[i], lows[i]) for i in range(10)]


def test_extremes_until_mid_day_cutoff():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 10, off, 30)) == 10

    # Cut-off at the close of the 10:04 bar: bars 10:00..10:04 only (not the 10:07 spike).
    cutoff = srv_to_utc(DAY, 10, 5, off)
    assert range_live.extremes_until(cutoff) == (4015, 3995)
    # One microsecond earlier the 10:04 bar is not closed yet.
    assert range_live.extremes_until(cutoff - timedelta(microseconds=1)) == (4013, 3995)
    # Close of the first bar.
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 1, off)) == (4010, 4000)
    # Whole cache.
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 10, off)) == (4040, 3995)
    # Before the first bar closed / naive None input.
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 0, off, 59)) is None
    assert range_live.extremes_until(None) is None
    # The cache does not reach 10:11 yet.
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 11, off)) is None


def test_refresh_intraday_is_incremental_and_skips_forming_bar():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    # 10:05:20 → bars 10:00..10:04 are closed, 10:05 is forming.
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 5, off, 20)) == 5
    assert range_live._intra.last_bar_utc == srv_to_utc(DAY, 10, 4, off)
    assert range_live._intra.covered_until == srv_to_utc(DAY, 10, 5, off)
    # Same minute again: nothing new can be closed → no MT5 rates call.
    n_calls = len(mt5.calls)
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 5, off, 50)) == 0
    assert len(mt5.calls) == n_calls
    # Later: only bars newer than last_bar_utc are requested.
    assert range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 8, off, 5)) == 3
    assert mt5.calls[-1][0] == TF_M1
    assert mt5.calls[-1][1] == srv_to_utc(DAY, 10, 5, off)
    assert len(range_live._intra.bars) == 8
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 8, off)) == (4040, 3995)


def test_missing_last_bar_is_not_claimed_until_it_arrives():
    off = 2
    all_bars = ten_bars()
    mt5 = FakeMT5(off, m1_bars=all_bars[:4])  # 10:00..10:03 — the 10:04 bar has not arrived
    cutoff = srv_to_utc(DAY, 10, 5, off)

    # 10:05:00.5: the 10:04 bar should be closed but MT5 does not have it yet.
    range_live.refresh_intraday(mt5, "XAUUSD", cutoff + timedelta(milliseconds=500))
    assert range_live._intra.covered_until == srv_to_utc(DAY, 10, 4, off)
    assert range_live.extremes_until(cutoff) is None
    # Minutes that did arrive are still served.
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 4, off)) == (4013, 3995)

    # The bar arrives; the next refresh picks it up.
    mt5.m1_bars.append(all_bars[4])
    range_live.refresh_intraday(mt5, "XAUUSD", cutoff + timedelta(seconds=2))
    assert range_live._intra.covered_until == cutoff
    assert range_live.extremes_until(cutoff) == (4015, 3995)


def test_missing_last_bar_is_claimed_after_20_seconds():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars()[:4])  # the 10:04 minute had no ticks
    cutoff = srv_to_utc(DAY, 10, 5, off)

    range_live.refresh_intraday(mt5, "XAUUSD", cutoff + timedelta(seconds=19, milliseconds=900))
    assert range_live.extremes_until(cutoff) is None

    range_live.refresh_intraday(mt5, "XAUUSD", cutoff + timedelta(seconds=20))
    assert range_live._intra.covered_until == cutoff
    assert range_live.extremes_until(cutoff) == (4013, 3995)


def test_lookup_cost_is_small():
    off = 2
    bars = [m1(DAY, 1 + i // 60, i % 60, 4010 + i * 0.01, 4000) for i in range(1380)]
    mt5 = FakeMT5(off, m1_bars=bars)
    range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 23, 59, off, 59))
    cutoff = srv_to_utc(DAY, 1, 1, off)  # worst case: first bar of a full day
    t0 = time.perf_counter()
    ext, sofar, v, ratio, rv = bot._rangev_eval(cutoff, 0.75, 1.25)
    bot._range_tags(cutoff, ext, sofar, v, ratio, rv)
    assert ext == (4010, 4000)
    assert time.perf_counter() - t0 < 0.05  # spec target: < 50 ms before order_send


# ---------------------------------------------------------------- ON / IB windows


def on_ib_bars() -> list[dict]:
    # Fillers keep last_bar fresh at the 17:29 / 17:30 snapshots (stale guard).
    # High/low stay inside the IB extremes so ON / IB / day_high stay unchanged.
    fillers = [m1(DAY, 16, m, 4040, 4030) for m in range(31, 60)]
    fillers += [m1(DAY, 17, m, 4040, 4030) for m in range(0, 29)]
    return [
        m1(DAY, 10, 0, 4010, 4000),  # ON
        m1(DAY, 16, 29, 4020, 4005),  # ON (last minute before 16:30) → ON = 4020 - 4000
        m1(DAY, 16, 30, 4050, 4030),  # IB (first minute)
        *fillers,
        m1(DAY, 17, 29, 4040, 4025),  # IB (last minute) → IB = 4050 - 4025
        m1(DAY, 17, 30, 4100, 4090),  # neither
    ]


@pytest.mark.parametrize("off_hours", [2, 3])
def test_on_ib_windows(off_hours):
    mt5 = FakeMT5(off_hours, m1_bars=on_ib_bars())

    # 17:29:30 server: the 17:29 bar is forming, IB is not complete.
    snap = range_live.snapshot(mt5, "XAUUSD", srv_to_utc(DAY, 17, 29, off_hours, 30))
    assert snap["on_range"] == 20.0
    assert snap["ib_range"] is None
    assert snap["day_high"] == 4050.0

    # 17:30:10 server: IB window closed.
    snap = range_live.snapshot(mt5, "XAUUSD", srv_to_utc(DAY, 17, 30, off_hours, 10))
    assert snap["on_range"] == 20.0
    assert snap["ib_range"] == 25.0

    # 17:31:10 server: the 17:30 bar moves the day high but not ON / IB.
    snap = range_live.snapshot(mt5, "XAUUSD", srv_to_utc(DAY, 17, 31, off_hours, 10))
    assert (snap["on_range"], snap["ib_range"], snap["day_high"]) == (20.0, 25.0, 4100.0)
    assert snap["ts"] == srv_to_utc(DAY, 17, 31, off_hours).isoformat()

    # Per-trade values as known at the cut-off.
    assert range_live.on_ib_until(srv_to_utc(DAY, 16, 0, off_hours)) == (10.0, None)
    assert range_live.on_ib_until(srv_to_utc(DAY, 16, 30, off_hours)) == (20.0, None)
    assert range_live.on_ib_until(srv_to_utc(DAY, 17, 29, off_hours)) == (20.0, None)
    assert range_live.on_ib_until(srv_to_utc(DAY, 17, 30, off_hours)) == (20.0, 25.0)
    assert range_live.on_ib_until(srv_to_utc(DAY, 18, 0, off_hours)) == (None, None)  # not reached


# ---------------------------------------------------------------- snapshot


def test_snapshot_has_exactly_the_range_live_columns():
    sql = Path(__file__).with_name("sql").joinpath("range_live_10-12.sql").read_text("utf-8")
    table = sql.split("create table if not exists public.range_live", 1)[1].split("\n);", 1)[0]
    sql_cols = re.findall(r"^\s+(\w+)\s+(?:timestamptz|date|numeric)\b", table, flags=re.M)
    assert [c for c in sql_cols if c != "created_at"] == RANGE_LIVE_COLUMNS

    off = 2
    series = flat_d1_series()
    d1_bars = [d1(DAY - timedelta(days=len(series) - i), *vals) for i, vals in enumerate(series)]
    m1_bars = [
        m1(DAY, 10, 0, 4010.1234, 4000.0, o=4001.0, c=4005.0),
        m1(DAY, 10, 1, 4015.0, 4003.0, o=4005.0, c=4012.0),
    ]
    mt5 = FakeMT5(off, d1_bars=d1_bars, m1_bars=m1_bars)
    now = srv_to_utc(DAY, 10, 2, off, 37)
    range_live.refresh_daily(mt5, "XAUUSD", now)
    # ATR15 of the last M15 bar closed before `now`.
    atr15._cache = {now.replace(minute=0, second=0) - timedelta(minutes=30): 15.12345}

    snap = range_live.snapshot(mt5, "XAUUSD", now)

    assert list(snap) == RANGE_LIVE_COLUMNS
    assert snap == {
        "ts": srv_to_utc(DAY, 10, 2, off).isoformat(),  # floored to the minute
        "server_day": "2026-12-10",
        "last_bar_utc": srv_to_utc(DAY, 10, 1, off).isoformat(),
        "day_open": 4001.0,
        "day_high": 4015.0,
        "day_low": 4000.0,
        "last_price": 4012.0,
        "range_sofar": 15.0,
        "pos_in_range": 0.8,  # (4012 - 4000) / 15
        "v": 20.0,
        "atr_d": 22.143,
        "adr_d": 20.0,
        "range_ratio": 0.75,  # 15 / 20
        "on_range": 15.0,
        "ib_range": None,
        "atr15": 15.123,
    }


# ---------------------------------------------------------------- stale / market closed


def _stale_log_lines(caplog, needle: str) -> list[str]:
    return [r.message for r in caplog.records if needle in r.message]


def test_snapshot_writes_when_last_bar_is_one_minute_old():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    # 10:05:20 server: last closed bar is 10:04 (close at 10:05) → about 20s old.
    now = srv_to_utc(DAY, 10, 5, off, 20)
    snap = range_live.snapshot(mt5, "XAUUSD", now)
    assert snap is not None
    assert snap["last_bar_utc"] == srv_to_utc(DAY, 10, 4, off).isoformat()


def test_snapshot_none_when_last_bar_is_eleven_minutes_old(caplog):
    off = 2
    last_open = srv_to_utc(DAY, 10, 4, off)
    mt5 = FakeMT5(off, m1_bars=ten_bars()[:5])  # 10:00..10:04
    # Close of 10:04 is 10:05; 11 min later → 10:16, plus late-bar grace so coverage is claimed.
    stale_now = last_open + timedelta(minutes=12, seconds=25)
    with caplog.at_level(logging.INFO, logger="xaubot.range_live"):
        assert range_live.snapshot(mt5, "XAUUSD", stale_now) is None
    stale_lines = _stale_log_lines(caplog, "market closed/stale, not writing")
    assert len(stale_lines) == 1


def test_thirty_stale_snapshots_log_once(caplog):
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars()[:5])
    stale_now = srv_to_utc(DAY, 10, 4, off) + timedelta(minutes=12, seconds=25)
    with caplog.at_level(logging.INFO, logger="xaubot.range_live"):
        for i in range(30):
            assert range_live.snapshot(mt5, "XAUUSD", stale_now + timedelta(seconds=i)) is None
    assert len(_stale_log_lines(caplog, "market closed/stale, not writing")) == 1


def test_fresh_bar_after_stale_resumes_writing(caplog):
    off = 2
    bars = ten_bars()[:5]
    mt5 = FakeMT5(off, m1_bars=bars)
    stale_now = srv_to_utc(DAY, 10, 4, off) + timedelta(minutes=12, seconds=25)
    with caplog.at_level(logging.INFO, logger="xaubot.range_live"):
        assert range_live.snapshot(mt5, "XAUUSD", stale_now) is None
        # Later minute: new closed bars arrive (through 10:09) so last_bar is fresh again.
        mt5.m1_bars = ten_bars()
        fresh_now = stale_now + timedelta(minutes=1)
        snap = range_live.snapshot(mt5, "XAUUSD", fresh_now)
    assert snap is not None
    assert snap["last_bar_utc"] == srv_to_utc(DAY, 10, 9, off).isoformat()
    assert len(_stale_log_lines(caplog, "writing resumed")) == 1


def test_weekend_offset_jump_writes_no_row():
    """Frozen Friday bars; offset +1h re-labels last_bar_utc; Saturday now is still stale."""
    fri = date(2026, 12, 18)
    off = 2
    bars = [
        m1(fri, 23, 54, 3658.5, 3657.5, c=3658.01),
        m1(fri, 23, 55, 3658.2, 3657.4, c=3658.00),
        m1(fri, 23, 56, 3658.1, 3657.3, c=3657.95),
    ]
    mt5 = FakeMT5(off, m1_bars=bars, ignore_window=True)
    friday_now = srv_to_utc(fri, 23, 57, off, 20)
    snap = range_live.snapshot(mt5, "XAUUSD", friday_now)
    assert snap is not None
    assert snap["last_bar_utc"] == srv_to_utc(fri, 23, 56, off).isoformat()

    saturday = datetime(2026, 12, 19, 10, 0, 25, tzinfo=UTC)
    assert range_live.snapshot(mt5, "XAUUSD", saturday) is None

    mt5.off = timedelta(hours=off + 1)  # frozen tick made the offset jump +1h
    assert range_live.snapshot(mt5, "XAUUSD", saturday) is None


def test_range_stale_min_env_blocks_after_six_minutes(caplog):
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars()[:5])
    last_close = srv_to_utc(DAY, 10, 5, off)  # close of the 10:04 bar
    with (
        patch.object(range_live, "RANGE_STALE_MIN", 5),
        caplog.at_level(logging.INFO, logger="xaubot.range_live"),
    ):
        # Under 5 min after close (plus late-bar grace): still writes.
        assert (
            range_live.snapshot(mt5, "XAUUSD", last_close + timedelta(minutes=4, seconds=25))
            is not None
        )
        range_live.reset()
        # 6 min after close: blocked.
        assert (
            range_live.snapshot(mt5, "XAUUSD", last_close + timedelta(minutes=6, seconds=25))
            is None
        )
    assert len(_stale_log_lines(caplog, "market closed/stale, not writing")) == 1


# ---------------------------------------------------------------- failures never raise


def test_mt5_failures_return_none_and_keep_cache():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 5, off, 20))
    before = list(range_live._intra.bars)

    mt5.fail = True
    later = srv_to_utc(DAY, 10, 8, off, 5)
    assert range_live.refresh_daily(mt5, "XAUUSD", later) is None
    assert range_live.refresh_intraday(mt5, "XAUUSD", later) is None
    assert range_live.snapshot(mt5, "XAUUSD", later) is None  # cache not current → no stale row
    assert range_live._intra.bars == before
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 5, off)) == (4015, 3995)
    assert range_live.extremes_until(srv_to_utc(DAY, 10, 8, off)) is None


def test_unknown_offset_skips_instead_of_guessing():
    mt5 = MagicMock()  # server_utc_offset() is not a timedelta
    assert range_live.refresh_daily(mt5, "XAUUSD") is None
    assert range_live.refresh_intraday(mt5, "XAUUSD") is None
    assert range_live.snapshot(mt5, "XAUUSD") is None
    mt5.copy_rates.assert_not_called()
    assert range_live.current_day() is None


def test_offset_change_rebuilds_cache():
    mt5 = FakeMT5(2, m1_bars=ten_bars())
    range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 5, 2, 20))
    assert len(range_live._intra.bars) == 5
    mt5.off = timedelta(hours=3)  # e.g. first fresh tick after a weekend start / DST
    range_live.refresh_intraday(mt5, "XAUUSD", srv_to_utc(DAY, 10, 5, 3, 20))
    assert len(range_live._intra.bars) == 5
    assert range_live._intra.last_bar_utc == srv_to_utc(DAY, 10, 4, 3)


# ---------------------------------------------------------------- bot.py: housekeep


def _env(**overrides: str):
    base = {
        "MT5_SYMBOL": "XAUUSD",
        "RANGE_LIVE": "1",
        "RANGEV_MODE": "shadow",
        "RANGEV_LO": "0.75",
        "RANGEV_HI": "1.25",
        "MINTP_MODE": "off",
        "FAR_MODE": "off",
        "ATR15_MODE": "off",
        "PREOPEN_CHECK": "0",
        "DRY_RUN": "0",
        "MAX_AGE_SEC": "0",
        "MAX_OPEN": "6",
        "LOT_SIZE": "0.01",
    }
    base.update(overrides)
    return patch.dict(os.environ, base)


def test_housekeep_upserts_one_row_per_minute():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    db = MagicMock()
    t1 = srv_to_utc(DAY, 10, 5, off, 20)
    with _env(), patch.object(bot, "utcnow", return_value=t1):
        bot.run_range_live_step(db, mt5)
        bot.run_range_live_step(db, mt5)  # same minute → no second write
    db.table.assert_called_once_with("range_live")
    upsert = db.table.return_value.upsert
    upsert.assert_called_once()
    row = upsert.call_args.args[0]
    assert upsert.call_args.kwargs == {"on_conflict": "ts"}
    assert list(row) == RANGE_LIVE_COLUMNS
    assert row["ts"] == srv_to_utc(DAY, 10, 5, off).isoformat()
    assert row["range_sofar"] == 20.0  # 4015 - 3995

    with _env(), patch.object(bot, "utcnow", return_value=t1 + timedelta(minutes=1)):
        bot.run_range_live_step(db, mt5)
    assert upsert.call_count == 2


def test_housekeep_range_live_0_refreshes_cache_without_writing():
    off = 2
    mt5 = FakeMT5(off, m1_bars=ten_bars())
    db = MagicMock()
    with _env(RANGE_LIVE="0"), patch.object(
        bot, "utcnow", return_value=srv_to_utc(DAY, 10, 5, off, 20)
    ):
        bot.run_range_live_step(db, mt5)
    db.table.assert_not_called()
    assert len(range_live._intra.bars) == 5  # RANGEV shadow still has its cache


def test_housekeep_full_rollback_makes_no_calls():
    mt5 = FakeMT5(2, m1_bars=ten_bars())
    db = MagicMock()
    with _env(RANGE_LIVE="0", RANGEV_MODE="off"):
        bot.run_range_live_step(db, mt5)
    assert mt5.events == []
    db.table.assert_not_called()


def test_housekeep_continues_when_range_step_fails():
    mt5 = MagicMock()
    db = MagicMock()
    last_step = ["start"]
    with (
        _env(),
        patch.object(bot, "run_range_live_step", side_effect=RuntimeError("supabase down")),
        patch.object(bot.m5_bars, "step"),
        patch.object(bot, "sync_gann_levels") as gann,
        patch.object(bot, "sync_daily_statics"),
        patch.object(bot, "check_orphans") as orphans,
        patch.object(bot.log, "exception") as log_exc,
    ):
        bot.run_housekeep_cycle(db, mt5, last_step=last_step)
    assert last_step[0] == "housekeep_done"
    gann.assert_called_once()
    orphans.assert_called_once()
    assert any(c.args[0] == "range_live housekeep failed" for c in log_exc.call_args_list)


# ---------------------------------------------------------------- bot.py: open_signal

OFF = 2
ENTRY_UTC = srv_to_utc(DAY, 10, 0, OFF)  # open of the Pine 5m signal bar
CUTOFF = ENTRY_UTC + timedelta(minutes=5)  # its close
TRADE_ID = "11111111-2222-3333-4444-555555555555"


class FakeBroker(FakeMT5):
    """FakeMT5 plus the order-side calls open_signal uses, with an ordered event log."""

    def positions(self, symbol=None, magic=None):
        return []

    def tick(self, symbol):
        return SimpleNamespace(ask=4100.0, bid=4100.0, time=0)

    def min_stop_distance(self, symbol):
        return 0.0

    def normalize_volume(self, lots, symbol):
        return round(lots, 2)

    def normalize_price(self, price, symbol):
        return round(float(price), 2)

    def open_market(self, symbol, side, volume, *, sl=None, tp=None, comment="", magic=None):
        self.events.append("open_market")
        return TradeResult(ok=True, ticket=777, price=4100.0, volume=volume, sl=sl, tp=tp)


def _broker() -> FakeBroker:
    """V = 60 (15 D1 bars of range 60). Range by 10:04 = 40, by 10:05 = 48 → ratio 0.80."""
    d1_bars = [d1(DAY - timedelta(days=i), 4130.0, 4070.0, 4100.0) for i in range(1, 16)]
    m1_bars = [
        m1(DAY, 10, 0, 4110.0, 4070.0),
        m1(DAY, 10, 1, 4105.0, 4080.0),
        m1(DAY, 10, 2, 4104.0, 4085.0),
        m1(DAY, 10, 3, 4103.0, 4090.0),
        m1(DAY, 10, 4, 4118.0, 4100.0),  # last minute of the signal bar extends the high
        m1(DAY, 10, 5, 4150.0, 4099.0),  # after the cut-off — must not count
    ]
    return FakeBroker(OFF, d1_bars=d1_bars, m1_bars=m1_bars)


def _trade() -> dict:
    return {
        "id": TRADE_ID,
        "direction": "long",
        "entry": 4100.0,
        "stop": 4090.0,
        "tp": 4160.0,
        "color": "ny",
        "entry_time": ENTRY_UTC.isoformat(),
        "created_at": CUTOFF.isoformat(),
        "lot_mult": 1,
    }


def _run_open(mt5: FakeBroker, *, now: datetime, **env_over: str):
    """Run bot.open_signal with Supabase helpers captured. Returns (result, updates, skips, emit)."""
    updates: list[dict] = []
    skips: list[tuple[str, dict | None]] = []

    def cap_update(_db, _tid, payload):
        updates.append(payload)

    def cap_skip(_db, _trade, reason, *, bot_seen_at=None, extra=None):
        skips.append((reason, extra))

    # ATR15 cache hit, so the only possible post-fill MT5 refresh is range_live's.
    atr15._cache = {ENTRY_UTC - timedelta(minutes=15): 10.0}
    with (
        _env(**env_over),
        patch.object(bot, "utcnow", return_value=now),
        patch.object(bot, "same_bar_open", return_value=False),
        patch.object(bot, "claim_signal", return_value=True),
        patch.object(bot, "update_trade", side_effect=cap_update),
        patch.object(bot, "finalize_skip_signal", side_effect=cap_skip),
        patch.object(bot, "bot_events") as ev,
    ):
        ev.emit = MagicMock()
        result = bot.open_signal(MagicMock(), mt5, _trade())
    return result, updates, skips, ev.emit


def _warm_cache(mt5: FakeBroker, now: datetime) -> None:
    """What startup / housekeep did before the signal arrived."""
    range_live.refresh_daily(mt5, "XAUUSD", now)
    range_live.refresh_intraday(mt5, "XAUUSD", now)
    mt5.events.clear()


EXPECTED_TAGS = {
    "range_server_day": "2026-12-10",
    "range_calc_at": CUTOFF.isoformat(),
    "range_day_high": 4118.0,
    "range_day_low": 4070.0,
    "range_sofar": 48.0,
    "range_v": 60.0,
    "range_atr_d": 60.0,
    "range_adr_d": 60.0,
    "range_ratio": 0.8,
    "range_on": 48.0,  # cut-off before 16:30 server: ON so far = range so far
    "range_ib": None,  # cut-off before 17:30 server
    "shadow_rangev": True,
}


def test_open_shadow_cache_hit_tags_trade_without_mt5_range_calls():
    mt5 = _broker()
    _warm_cache(mt5, CUTOFF + timedelta(seconds=1))  # cache already holds the 10:04 bar

    result, updates, skips, emit = _run_open(mt5, now=CUTOFF + timedelta(seconds=2))

    assert result is True and skips == []
    # Shadow never blocks, and range_live made no MT5 call at all.
    assert mt5.events == ["open_market"]
    payload = updates[-1]
    assert payload["mt5_ticket"] == 777
    assert {k: payload[k] for k in bot.RANGE_TAG_KEYS} == EXPECTED_TAGS
    shadow = [c for c in emit.call_args_list if c.args[1] == "shadow_filter"]
    assert len(shadow) == 1
    assert shadow[0].args[2] == (
        f"ShadowFilter rangev trade={TRADE_ID} color=ny sofar=48.0 v=60.0 ratio=0.8 "
        "lo=0.75 hi=1.25 would_block=1"
    )
    assert shadow[0].kwargs == {
        "trade_id": TRADE_ID,
        "data": {
            "filter": "rangev",
            "sofar": 48.0,
            "v": 60.0,
            "ratio": 0.8,
            "lo": 0.75,
            "hi": 1.25,
            "would_block": 1,
        },
    }


def test_open_cache_miss_computes_after_fill_only():
    mt5 = _broker()
    # Housekeep last ran 30 s before the signal bar closed: the 10:04 bar is missing.
    _warm_cache(mt5, CUTOFF - timedelta(seconds=30))
    assert range_live.extremes_until(CUTOFF) is None

    result, updates, _skips, emit = _run_open(mt5, now=CUTOFF + timedelta(seconds=2))

    assert result is True
    # No range_live MT5 call before order_send; the refresh comes after the fill.
    assert mt5.events[0] == "open_market"
    assert "copy_rates" in mt5.events[1:]
    # Tags use the complete signal bar (48, not the stale 40) and ignore the 10:05 bar.
    assert {k: updates[-1][k] for k in bot.RANGE_TAG_KEYS} == EXPECTED_TAGS
    assert [c.kwargs["data"]["would_block"] for c in emit.call_args_list if c.args[1] == "shadow_filter"] == [1]


def test_open_block_mode_skips_in_band_signal():
    mt5 = _broker()
    _warm_cache(mt5, CUTOFF + timedelta(seconds=1))

    result, updates, skips, emit = _run_open(
        mt5, now=CUTOFF + timedelta(seconds=2), RANGEV_MODE="block"
    )

    assert result is False
    assert "open_market" not in mt5.events
    assert updates == []
    assert skips == [("rangev ratio=0.80", EXPECTED_TAGS)]
    assert not [c for c in emit.call_args_list if c.args[1] == "shadow_filter"]


def test_open_block_mode_opens_outside_band_and_on_cache_miss():
    # Outside the band: ratio 0.80 with a band of 0.90..1.25.
    mt5 = _broker()
    _warm_cache(mt5, CUTOFF + timedelta(seconds=1))
    result, updates, skips, _ = _run_open(
        mt5, now=CUTOFF + timedelta(seconds=2), RANGEV_MODE="block", RANGEV_LO="0.90"
    )
    assert result is True and skips == []
    assert updates[-1]["shadow_rangev"] is False
    assert updates[-1]["range_ratio"] == 0.8

    # Cache miss: rv unknown before the order → never blocks.
    range_live.reset()
    mt5 = _broker()
    _warm_cache(mt5, CUTOFF - timedelta(seconds=30))
    result, updates, skips, _ = _run_open(
        mt5, now=CUTOFF + timedelta(seconds=2), RANGEV_MODE="block"
    )
    assert result is True and skips == []
    assert mt5.events[0] == "open_market"
    assert updates[-1]["shadow_rangev"] is True  # known only after the fill


def test_open_full_rollback_is_untouched_by_range_live():
    mt5 = _broker()
    result, updates, skips, emit = _run_open(
        mt5, now=CUTOFF + timedelta(seconds=2), RANGE_LIVE="0", RANGEV_MODE="off"
    )
    assert result is True and skips == []
    assert mt5.events == ["open_market"]  # no range_live MT5 calls, before or after
    assert not any(k in updates[-1] for k in bot.RANGE_TAG_KEYS)
    assert not [c for c in emit.call_args_list if c.args[1] == "shadow_filter"]


def test_open_survives_range_live_failure():
    mt5 = _broker()
    _warm_cache(mt5, CUTOFF + timedelta(seconds=1))
    with patch.object(range_live, "extremes_until", side_effect=RuntimeError("boom")):
        result, updates, skips, _ = _run_open(mt5, now=CUTOFF + timedelta(seconds=2))
    assert result is True and skips == []
    assert updates[-1]["mt5_ticket"] == 777
    assert {k: updates[-1][k] for k in bot.RANGE_TAG_KEYS} == dict.fromkeys(bot.RANGE_TAG_KEYS)
