"""Unit tests for m5_bars (no live MT5 / Supabase)."""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import m5_bars

TF_M5 = 5
UTC = timezone.utc


@contextmanager
def _env(**kwargs):
    saved = {k: os.environ.get(k) for k in kwargs}
    try:
        for k, v in kwargs.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        yield
    finally:
        for k, old in saved.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old


def _bar(server_dt: datetime, o=2000.0, h=2001.0, l=1999.0, c=2000.5, *, tick=10, spread=2):
    """MT5-shaped bar: time is broker-server clock as unix."""
    return {
        "time": int(server_dt.replace(tzinfo=UTC).timestamp()),
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "tick_volume": tick,
        "spread": spread,
    }


class FakeMT5:
    def __init__(self, off_hours: int, bars=()):
        self.off = timedelta(hours=off_hours)
        self.bars = list(bars)
        self.copy_calls: list = []
        self.fail_copy = False

    def server_utc_offset(self, symbol: str) -> timedelta:
        return self.off

    def copy_rates(self, symbol, timeframe, date_from, date_to, *, as_server_clock=False):
        if self.fail_copy:
            raise RuntimeError("mt5 down")
        self.copy_calls.append((symbol, timeframe, date_from, date_to))
        lo = int((date_from + self.off).timestamp())
        hi = int((date_to + self.off).timestamp())
        return [b for b in self.bars if lo <= b["time"] <= hi]


class TestM5Bars(unittest.TestCase):
    def setUp(self):
        m5_bars.reset()

    def tearDown(self):
        m5_bars.reset()

    def test_skips_forming_bar(self):
        """Case 1: last bar not closed → only closed bars written."""
        off = 2
        srv_base = datetime(2026, 12, 15, 18, 50, tzinfo=UTC)
        bars = [
            _bar(srv_base),
            _bar(srv_base + timedelta(minutes=5)),
            _bar(srv_base + timedelta(minutes=10)),
        ]
        now = datetime(2026, 12, 15, 17, 3, tzinfo=UTC)
        mt5 = FakeMT5(off, bars)
        upserts: list = []

        def db_call(name, rows):
            upserts.append((name, rows))

        with _env(M5_BARS_LOG="1"):
            m5_bars.step(db_call, mt5, "XAUUSD", now)

        self.assertEqual(len(upserts), 1)
        name, rows = upserts[0]
        self.assertEqual(name, "m5_bars_upsert")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["bar_utc"].startswith("2026-12-15T16:50:00"))
        self.assertTrue(rows[1]["bar_utc"].startswith("2026-12-15T16:55:00"))

    def test_server_offset_conversion(self):
        """Case 2: offset +2, server 18:50 → bar_utc 16:50 UTC."""
        off = 2
        srv = datetime(2026, 12, 15, 18, 50, tzinfo=UTC)
        now = datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
        mt5 = FakeMT5(off, [_bar(srv)])
        upserts: list = []

        with _env(M5_BARS_LOG="1"):
            m5_bars.step(lambda n, r: upserts.append(r), mt5, "XAUUSD", now)

        self.assertEqual(len(upserts), 1)
        self.assertTrue(upserts[0][0]["bar_utc"].startswith("2026-12-15T16:50:00"))
        self.assertEqual(upserts[0][0]["open"], 2000.0)

    def test_second_call_no_new_bars_skips_upsert(self):
        """Case 3: second call with no newer bars → no upsert."""
        off = 2
        srv = datetime(2026, 12, 15, 18, 50, tzinfo=UTC)
        now = datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
        mt5 = FakeMT5(off, [_bar(srv)])
        upserts: list = []

        def db_call(name, rows):
            upserts.append(rows)

        with _env(M5_BARS_LOG="1"):
            m5_bars.step(db_call, mt5, "XAUUSD", now)
            m5_bars.step(db_call, mt5, "XAUUSD", now + timedelta(minutes=1))

        self.assertEqual(len(upserts), 1)
        self.assertEqual(len(mt5.copy_calls), 2)

    def test_first_run_48h_window(self):
        """Case 4: first run uses a 48h lookback window."""
        off = 2
        now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
        mt5 = FakeMT5(off, [])
        with _env(M5_BARS_LOG="1"):
            m5_bars.step(lambda *_: None, mt5, "XAUUSD", now)
        self.assertEqual(len(mt5.copy_calls), 1)
        _sym, tf, date_from, date_to = mt5.copy_calls[0]
        self.assertEqual(tf, TF_M5)
        self.assertEqual(date_to, now)
        self.assertEqual(date_from, now - timedelta(hours=48))

    def test_exceptions_swallowed(self):
        """Case 5: copy_rates or Supabase errors do not escape."""
        off = 2
        now = datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
        mt5 = FakeMT5(off, [_bar(datetime(2026, 12, 15, 18, 50, tzinfo=UTC))])
        mt5.fail_copy = True
        with _env(M5_BARS_LOG="1"):
            m5_bars.step(lambda *_: None, mt5, "XAUUSD", now)

        m5_bars.reset()
        mt5.fail_copy = False

        def boom(_name, _rows):
            raise RuntimeError("supabase down")

        with _env(M5_BARS_LOG="1"):
            m5_bars.step(boom, mt5, "XAUUSD", now)

    def test_disabled_skips_mt5(self):
        """Case 6: M5_BARS_LOG=0 → no copy_rates."""
        mt5 = FakeMT5(2, [])
        with _env(M5_BARS_LOG="0"):
            m5_bars.step(
                lambda *_: (_ for _ in ()).throw(AssertionError("no db")),
                mt5,
                "XAUUSD",
                datetime.now(UTC),
            )
        self.assertEqual(mt5.copy_calls, [])


if __name__ == "__main__":
    unittest.main()
