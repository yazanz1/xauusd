"""Unit tests for MINTP / FAR / ATR15 live filters."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import atr15
import filters_live


def test_mintp_long_block():
    trade = {"entry": 100, "tp": 104.5, "direction": "long"}
    td = filters_live.tp_dist(trade)
    assert td == 4.5
    assert filters_live.is_mintp(td, 5.0) is True


def test_mintp_long_pass():
    trade = {"entry": 100, "tp": 105.01, "direction": "long"}
    td = filters_live.tp_dist(trade)
    assert abs(td - 5.01) < 1e-9
    assert filters_live.is_mintp(td, 5.0) is False


def test_mintp_short_exact_block():
    trade = {"entry": 100, "tp": 95, "direction": "short"}
    td = filters_live.tp_dist(trade)
    assert td == 5.0
    assert filters_live.is_mintp(td, 5.0) is True


def test_far_london_long_true():
    trade = {
        "entry": 100,
        "broken_level": 94,
        "direction": "long",
        "color": "london",
    }
    fd = filters_live.far_dist(trade)
    assert fd == 6.0
    assert filters_live.is_far("london", fd, {"london", "ny"}, 5.0) is True


def test_far_ny_short_false():
    trade = {
        "entry": 100,
        "broken_level": 103,
        "direction": "short",
        "color": "ny",
    }
    fd = filters_live.far_dist(trade)
    assert fd == 3.0
    assert filters_live.is_far("ny", fd, {"london", "ny"}, 5.0) is False


def test_far_yellow_none():
    trade = {
        "entry": 100,
        "broken_level": 91,
        "direction": "long",
        "color": "yellow",
    }
    fd = filters_live.far_dist(trade)
    assert fd == 9.0
    assert filters_live.is_far("yellow", fd, {"london", "ny"}, 5.0) is None


def test_is_atr_mid_band():
    assert filters_live.is_atr_mid(13.0, 13.0, 18.7) is False  # lo < a
    assert filters_live.is_atr_mid(13.01, 13.0, 18.7) is True
    assert filters_live.is_atr_mid(18.7, 13.0, 18.7) is True
    assert filters_live.is_atr_mid(18.71, 13.0, 18.7) is False
    assert filters_live.is_atr_mid(None, 13.0, 18.7) is None


def test_range_ratio():
    assert filters_live.range_ratio(45.0, 60.0) == 0.75
    assert filters_live.range_ratio(45.0, None) is None
    assert filters_live.range_ratio(None, 60.0) is None
    assert filters_live.range_ratio(45.0, 0) is None
    assert filters_live.range_ratio(45.0, -1.0) is None


def test_is_rangev_boundaries():
    assert filters_live.is_rangev(0.7499, 0.75, 1.25) is False
    assert filters_live.is_rangev(0.75, 0.75, 1.25) is True  # lo included
    assert filters_live.is_rangev(1.2499, 0.75, 1.25) is True
    assert filters_live.is_rangev(1.25, 0.75, 1.25) is False  # hi excluded
    assert filters_live.is_rangev(None, 0.75, 1.25) is None


def test_pos_in_range():
    assert filters_live.pos_in_range(100.0, 100.0, 120.0) == 0.0  # at the low
    assert filters_live.pos_in_range(120.0, 100.0, 120.0) == 1.0  # at the high
    assert filters_live.pos_in_range(110.0, 100.0, 120.0) == 0.5  # middle
    assert filters_live.pos_in_range(100.0, 100.0, 100.0) is None  # zero range
    assert filters_live.pos_in_range(None, 100.0, 120.0) is None


def test_wilder_atr_known_series():
    # Constant TR=2 → after SMA seed ATR stays 2.
    trs = [2.0] * 20
    atrs = atr15.wilder_atr(trs, period=14)
    assert atrs[13] == 2.0
    assert atrs[14] == 2.0
    assert atrs[19] == 2.0
    assert atrs[0] is None

    # Rising then stable: seed = mean(first 14), then ewm.
    trs2 = list(range(1, 15)) + [14, 14, 14]  # 1..14, then 14s
    atrs2 = atr15.wilder_atr(trs2, period=14)
    seed = sum(range(1, 15)) / 14.0
    assert abs(atrs2[13] - seed) < 1e-12
    alpha = 1.0 / 14.0
    expect = seed + alpha * (14 - seed)
    assert abs(atrs2[14] - expect) < 1e-12


def test_atr15_get_on_bar_close_boundary():
    """entry exactly at bar close → that bar is included."""
    base = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    opens = [base + timedelta(minutes=15 * i) for i in range(20)]
    highs = [101.0] * 20
    lows = [99.0] * 20
    closes = [100.0] * 20
    series = atr15.compute_atr_series(opens, highs, lows, closes, period=14)
    # Inject into module cache
    atr15._cache = series  # noqa: SLF001
    # First seeded ATR is index 13; use index 15 so the previous bar also has ATR.
    bar15_open = opens[15]
    bar15_close = bar15_open + timedelta(minutes=15)
    a_at_close = atr15.get(bar15_close)
    assert a_at_close is not None
    assert abs(a_at_close - series[bar15_open]) < 1e-12
    # One microsecond before close → previous closed bar (index 14)
    a_before = atr15.get(bar15_close - timedelta(microseconds=1))
    assert a_before is not None
    assert abs(a_before - series[opens[14]]) < 1e-12
