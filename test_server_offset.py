"""Server UTC offset: stale closed-market ticks must not flip the cache (13.12)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import mt5_client
from mt5_client import MT5Client, resolve_server_utc_offset

UTC = timezone.utc


def _server_unix(hour: int, minute: int, day: int = 14) -> int:
    """Unix-shaped broker server clock (not real UTC)."""
    return int(datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp())


class TestResolveFreshness(unittest.TestCase):
    def test_stale_tick_keeps_plus_two(self) -> None:
        """Tick stuck at 23:56 server; now 22:55 / 23:55 / 00:55 UTC → stay +2, not fresh."""
        cached = timedelta(hours=2)
        tick = _server_unix(23, 56, day=13)
        for hour, minute in ((22, 55), (23, 55), (0, 55)):
            day = 13 if hour >= 22 else 14
            now = datetime(2026, 12, day, hour, minute, tzinfo=UTC)
            off, fresh = resolve_server_utc_offset(
                tick, now, cached, prev_tick_time=tick
            )
            self.assertFalse(fresh, msg=f"now={now}")
            self.assertEqual(off, cached)

            off2, fresh2 = resolve_server_utc_offset(
                tick, now, cached, prev_tick_time=None
            )
            self.assertFalse(fresh2)
            self.assertEqual(off2, cached)


class TestOffsetConfirm(unittest.TestCase):
    def setUp(self) -> None:
        self.client = MT5Client.__new__(MT5Client)
        self.client._server_utc_offset = timedelta(hours=2)
        self.client._last_tick_time = {}
        self.client._offset_pending = {}

    def _call(self, tick_time: int, now: datetime, save: MagicMock) -> timedelta:
        tick = SimpleNamespace(time=tick_time)

        class _DT:
            @staticmethod
            def now(tz=None):
                return now

        with (
            patch.object(self.client, "tick", return_value=tick),
            patch.object(mt5_client, "datetime", _DT),
            patch.object(mt5_client, "_save_server_offset", save),
        ):
            return self.client.server_utc_offset("XAUUSD")

    def test_three_fresh_plus_three_switches(self) -> None:
        """Three consecutive fresh ticks at +3 → accept; fewer do not."""
        base_utc = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
        t0 = int((base_utc + timedelta(hours=3)).timestamp()) - 10
        self.client._last_tick_time["XAUUSD"] = t0
        save = MagicMock()

        def step(seconds: int) -> timedelta:
            now = base_utc + timedelta(seconds=seconds)
            tt = int((now + timedelta(hours=3)).timestamp())
            return self._call(tt, now, save)

        self.assertEqual(step(1), timedelta(hours=2))
        self.assertEqual(step(2), timedelta(hours=2))
        save.assert_not_called()
        self.assertEqual(step(3), timedelta(hours=3))
        save.assert_called_once()
        self.assertEqual(self.client._server_utc_offset, timedelta(hours=3))

    def test_one_fresh_plus_three_does_not_switch(self) -> None:
        base_utc = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
        t0 = int((base_utc + timedelta(hours=3)).timestamp()) - 5
        self.client._last_tick_time["XAUUSD"] = t0
        save = MagicMock()
        now = base_utc + timedelta(seconds=1)
        tt = int((now + timedelta(hours=3)).timestamp())
        self.assertEqual(self._call(tt, now, save), timedelta(hours=2))
        save.assert_not_called()
        self.assertEqual(self.client._server_utc_offset, timedelta(hours=2))

    def test_empty_cache_accepts_first_fresh(self) -> None:
        """No cached offset + one fresh +2 tick → accept and save immediately."""
        self.client._server_utc_offset = None
        base_utc = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
        t0 = int((base_utc + timedelta(hours=2)).timestamp()) - 5
        self.client._last_tick_time["XAUUSD"] = t0
        save = MagicMock()
        now = base_utc + timedelta(seconds=1)
        tt = int((now + timedelta(hours=2)).timestamp())
        self.assertEqual(self._call(tt, now, save), timedelta(hours=2))
        save.assert_called_once_with(timedelta(hours=2))
        self.assertEqual(self.client._server_utc_offset, timedelta(hours=2))


class TestNoRowWithoutNewBar(unittest.TestCase):
    def test_snapshot_none_when_last_bar_unchanged(self) -> None:
        import range_live
        from test_range_live import DAY, FakeMT5, srv_to_utc, ten_bars

        range_live.reset()
        off = 2
        mt5 = FakeMT5(off, m1_bars=ten_bars())
        t1 = srv_to_utc(DAY, 10, 5, off, 20)
        snap1 = range_live.snapshot(mt5, "XAUUSD", t1)
        self.assertIsNotNone(snap1)

        # New closed bar at 10:06 → a row is allowed.
        snap2 = range_live.snapshot(mt5, "XAUUSD", t1 + timedelta(minutes=1))
        self.assertIsNotNone(snap2)
        self.assertNotEqual(snap1["last_bar_utc"], snap2["last_bar_utc"])

        # Absorb remaining bars, then another minute with nothing new → no row.
        t_late = srv_to_utc(DAY, 10, 12, off, 30)
        snap3 = range_live.snapshot(mt5, "XAUUSD", t_late)
        self.assertIsNotNone(snap3)
        snap4 = range_live.snapshot(mt5, "XAUUSD", t_late + timedelta(minutes=1))
        self.assertIsNone(snap4)


if __name__ == "__main__":
    unittest.main()
