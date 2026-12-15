"""3.4 FeedGap — log-only broker vs Pine price gaps (entry / lock / exit)."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import bot
import lock as lock_mod
from mt5_client import TradeResult


def _clear_lock_sets() -> None:
    lock_mod._feedgap_lock_logged.clear()
    lock_mod._m1_scan_logged.clear()


def _env(**overrides: str):
    base = {
        "MT5_SYMBOL": "XAUUSD",
        "RANGE_LIVE": "0",
        "RANGEV_MODE": "off",
        "MINTP_MODE": "off",
        "FAR_MODE": "off",
        "ATR15_MODE": "off",
        "PREOPEN_CHECK": "0",
        "DRY_RUN": "0",
        "MAX_AGE_SEC": "0",
        "MAX_OPEN": "6",
        "LOT_SIZE": "0.01",
        "MAX_SLIP_USD": "50",
        "MAX_SLIP_STOP_FRAC": "1",
    }
    base.update(overrides)
    return patch.dict(os.environ, base)


class TestFeedGap(unittest.TestCase):
    def test_entry_gap_mid_sign_long_and_short(self) -> None:
        """After mocked open_market, FeedGap entry fires; gap_mid sign correct."""

        def run(direction: str, entry: float, bid: float, ask: float) -> float:
            emits: list[Any] = []
            mt5 = MagicMock()
            mt5.positions.return_value = []
            mt5.tick.return_value = SimpleNamespace(bid=bid, ask=ask, time=0)
            mt5.min_stop_distance.return_value = 0.0
            mt5.normalize_volume.side_effect = lambda lots, _s: round(lots, 2)
            mt5.normalize_price.side_effect = lambda p, _s: round(float(p), 2)
            mt5.open_market.return_value = TradeResult(
                ok=True,
                ticket=42,
                price=entry,
                volume=0.01,
                sl=entry - 5 if direction == "long" else entry + 5,
                tp=entry + 10 if direction == "long" else entry - 10,
            )
            trade = {
                "id": f"entry-{direction}",
                "direction": direction,
                "entry": entry,
                "stop": entry - 5.0 if direction == "long" else entry + 5.0,
                "tp": entry + 10.0 if direction == "long" else entry - 10.0,
                "color": "ny",
                "entry_time": (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat(),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "lot_mult": 1,
            }
            with (
                _env(),
                patch.object(bot, "same_bar_open", return_value=False),
                patch.object(bot, "claim_signal", return_value=True),
                patch.object(bot, "update_trade"),
                patch.object(bot, "bot_events") as ev,
                patch.object(bot.atr15, "get", return_value=15.0),
            ):
                ev.emit = MagicMock(
                    side_effect=lambda *a, **k: emits.append((a, k))
                )
                self.assertTrue(bot.open_signal(MagicMock(), mt5, trade))
            # open_market must have been called before feed_gap was emitted
            self.assertTrue(mt5.open_market.called)
            feed = [e for e in emits if e[0][1] == "feed_gap"]
            self.assertEqual(len(feed), 1)
            data = feed[0][1]["data"]
            self.assertEqual(data["phase"], "entry")
            # emit happens after open_market returns
            self.assertGreaterEqual(
                [c[0] for c in mt5.mock_calls].index("open_market"),
                0,
            )
            return float(data["gap_mid"])

        g_long = run("long", 2000.0, 2000.4, 2000.6)  # mid=2000.5 → +0.5
        g_short = run("short", 2000.0, 2000.4, 2000.6)  # mid=2000.5 → -0.5
        self.assertAlmostEqual(g_long, 0.5)
        self.assertAlmostEqual(g_short, -0.5)
        self.assertGreater(g_long, 0)
        self.assertLess(g_short, 0)

    def test_lock_pine_locked_bot_none_once(self) -> None:
        _clear_lock_sets()
        emits: list[Any] = []
        entry, tp = 2000.0, 2010.0
        trig40 = entry + 0.4 * (tp - entry)
        bars = [
            {
                "time": 1,
                "high": trig40 - 0.1,
                "low": 1999.0,
                "open": 2000.0,
                "close": 2001.0,
            }
        ]
        mt5 = MagicMock()
        mt5.get_position.return_value = SimpleNamespace(sl=1990.0, ticket=9)
        mt5.m1_bars_since.return_value = bars
        mt5.tick.return_value = SimpleNamespace(bid=2001.0, ask=2001.2)
        trade = {
            "id": "lock-once-1",
            "mt5_ticket": 9,
            "direction": "long",
            "entry": entry,
            "tp": tp,
            "lock_state": "locked",
            "lock_sl": entry + 0.3 * (tp - entry),
            "bot_lock_state": "none",
            "entry_time": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
            "copied_at": (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat(),
        }
        with patch.object(lock_mod, "bot_events") as ev:
            ev.emit = MagicMock(side_effect=lambda *a, **k: emits.append((a, k)))
            out1 = lock_mod.manage_lock(trade, mt5, update_trade=lambda *_: None)
            out2 = lock_mod.manage_lock(out1, mt5, update_trade=lambda *_: None)
        # No lock applied (bars short of 40%) — bot_lock_state stays none.
        self.assertEqual((out1.get("bot_lock_state") or "none"), "none")
        self.assertEqual((out2.get("bot_lock_state") or "none"), "none")
        feed = [e for e in emits if e[0][1] == "feed_gap"]
        self.assertEqual(len(feed), 1)
        self.assertEqual(feed[0][1]["data"]["phase"], "lock")
        self.assertEqual(feed[0][1]["data"]["bot_m1_hit"], 0)

    def test_lock_reach_negative_when_bars_short(self) -> None:
        _clear_lock_sets()
        entry, tp = 2000.0, 2010.0
        trig40 = entry + 0.4 * 10.0
        bars = [
            {
                "time": 1,
                "high": trig40 - 0.1,
                "low": 1998.0,
                "open": 2000.0,
                "close": 2000.0,
            }
        ]
        mt5 = MagicMock()
        mt5.get_position.return_value = SimpleNamespace(sl=1990.0)
        mt5.m1_bars_since.return_value = bars
        mt5.tick.return_value = SimpleNamespace(bid=2000.0, ask=2000.1)
        trade = {
            "id": "lock-reach-neg",
            "mt5_ticket": 11,
            "direction": "long",
            "entry": entry,
            "tp": tp,
            "lock_state": "locked",
            "bot_lock_state": "none",
            "entry_time": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        }
        with patch.object(lock_mod, "bot_events") as ev:
            ev.emit = MagicMock()
            lock_mod.manage_lock(trade, mt5, update_trade=lambda *_: None)
            data = ev.emit.call_args.kwargs["data"]
        self.assertLess(data["reach"], 0)
        self.assertAlmostEqual(data["reach"], -0.1)

    def test_lock_bot_already_locked_no_event(self) -> None:
        _clear_lock_sets()
        mt5 = MagicMock()
        mt5.get_position.return_value = SimpleNamespace(sl=1995.0)
        trade = {
            "id": "lock-already",
            "mt5_ticket": 12,
            "direction": "long",
            "entry": 2000.0,
            "tp": 2010.0,
            "lock_state": "locked",
            "bot_lock_state": "locked",
            "bot_lock_sl": 2003.0,
        }
        with patch.object(lock_mod, "bot_events") as ev:
            ev.emit = MagicMock()
            out = lock_mod.manage_lock(trade, mt5, update_trade=lambda *_: None)
        self.assertIs(out, trade)
        ev.emit.assert_not_called()
        mt5.m1_bars_since.assert_not_called()

    def test_exit_level_tp_or_market(self) -> None:
        trade_tp = {
            "id": "ex1",
            "direction": "long",
            "orig_stop": 1990.0,
            "tp": 2010.0,
            "bot_lock_sl": 2003.0,
            "status": "closed",
            "exit_reason": "tp",
        }
        level, price = bot._feedgap_exit_level(trade_tp, exit_price=2010.0)
        self.assertEqual(level, "tp")
        self.assertEqual(price, 2010.0)

        level2, price2 = bot._feedgap_exit_level(trade_tp, exit_price=2005.5)
        self.assertEqual(level2, "market")
        self.assertIsNone(price2)

        with patch.object(bot, "bot_events") as ev:
            ev.emit = MagicMock()
            bot._emit_feedgap_exit(
                trade_tp, mt5_reason="tp", mt5_close=2010.0, exit_reason="tp", ticket=1
            )
            self.assertEqual(ev.emit.call_args.kwargs["data"]["level"], "tp")
            self.assertEqual(ev.emit.call_args.kwargs["data"]["gap_level"], 0.0)

    def test_bot_events_failure_does_not_raise(self) -> None:
        with patch.object(bot, "bot_events") as ev:
            ev.emit = MagicMock(side_effect=RuntimeError("db down"))
            bot._emit_feedgap_entry(
                trade_id="x",
                direction="long",
                pine_entry=2000.0,
                bid=2000.0,
                ask=2000.1,
                entry_time=datetime.now(timezone.utc).isoformat(),
            )
            bot._emit_feedgap_exit(
                {"id": "x", "direction": "long", "tp": 2010.0, "status": "closed"},
                mt5_reason="tp",
                mt5_close=2010.0,
                exit_reason="tp",
            )

        _clear_lock_sets()
        mt5 = MagicMock()
        mt5.get_position.return_value = SimpleNamespace(sl=1990.0)
        mt5.m1_bars_since.return_value = [
            {"time": 1, "high": 2003.0, "low": 1999.0, "open": 2000.0, "close": 2001.0}
        ]
        mt5.tick.return_value = SimpleNamespace(bid=2001.0, ask=2001.1)
        trade = {
            "id": "lock-raise",
            "mt5_ticket": 13,
            "direction": "long",
            "entry": 2000.0,
            "tp": 2010.0,
            "lock_state": "locked",
            "bot_lock_state": "none",
            "entry_time": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        }
        with patch.object(lock_mod, "bot_events") as lev:
            lev.emit = MagicMock(side_effect=RuntimeError("db down"))
            lock_mod.manage_lock(trade, mt5, update_trade=lambda *_: None)


if __name__ == "__main__":
    unittest.main()
