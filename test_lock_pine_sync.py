"""3.12 PINE_LOCK_SYNC — webhook lock_state as fallback when M1 did not hit 40%."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import lock as lock_mod
from mt5_client import TradeResult


def _trade(**over) -> dict:
    base = {
        "id": "pine-sync-1",
        "mt5_ticket": 99,
        "direction": "long",
        "entry": 2000.0,
        "tp": 2010.0,
        "stop": 1990.0,
        "orig_stop": 1990.0,
        "mt5_fill_price": 2000.0,
        "bot_lock_state": "none",
        "lock_state": "none",
        "lock_sl": 2003.5,
        "entry_time": datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).isoformat(),
        "copied_at": datetime(2026, 12, 1, 10, 1, tzinfo=timezone.utc).isoformat(),
    }
    base.update(over)
    return base


def _mt5(*, bid: float, ask: float | None = None) -> MagicMock:
    ask = bid if ask is None else ask
    mt5 = MagicMock()
    mt5.get_position.return_value = SimpleNamespace(sl=1990.0, ticket=99)
    mt5.tick.return_value = SimpleNamespace(bid=bid, ask=ask)
    mt5.min_stop_distance.return_value = 0.0
    mt5.normalize_price.side_effect = lambda p, _s: round(float(p), 2)
    mt5.set_sl.return_value = TradeResult(ok=True, ticket=99, sl=2003.0, retcode=10009)
    mt5.safe_close_position.return_value = TradeResult(
        ok=True, ticket=99, price=bid, retcode=10009
    )
    return mt5


class TestPineLockSync(unittest.TestCase):
    def setUp(self) -> None:
        lock_mod._feedgap_lock_logged.clear()
        lock_mod._m1_scan_logged.clear()

    def _run(self, trade, mt5, *, env: dict[str, str], hit: bool):
        updates: list[dict] = []

        def cap(_tid, payload):
            updates.append(payload)

        with (
            patch.dict(os.environ, env, clear=False),
            patch.object(lock_mod, "_m1_hit_40", return_value=(hit, [])),
            patch.object(lock_mod, "bot_events") as ev,
        ):
            ev.emit = MagicMock()
            out = lock_mod.manage_lock(trade, mt5, update_trade=cap)
        return out, updates, ev.emit

    def test_pine_fallback_sets_sl_when_price_ok(self) -> None:
        # 30% lock for long: 2000 + 0.3*10 = 2003; bid above that.
        trade = _trade(lock_state="locked")
        mt5 = _mt5(bid=2005.0, ask=2005.2)
        out, updates, emit = self._run(
            trade, mt5, env={"PINE_LOCK_SYNC": "1", "LOCK_ENABLE": "1"}, hit=False
        )
        self.assertEqual(out.get("bot_lock_state"), "locked")
        self.assertEqual(out.get("bot_lock_source"), "pine")
        mt5.set_sl.assert_called_once()
        sent_sl = mt5.set_sl.call_args.args[1]
        self.assertAlmostEqual(float(sent_sl), 2003.0, places=2)
        lock_events = [c for c in emit.call_args_list if c.args[1] == "lock"]
        self.assertEqual(len(lock_events), 1)
        self.assertEqual(lock_events[0].kwargs["data"]["source"], "pine")
        self.assertEqual(lock_events[0].kwargs["data"]["pine_lock_sl"], 2003.5)

    def test_pine_fallback_market_closes_when_past_lock(self) -> None:
        trade = _trade(lock_state="locked")
        mt5 = _mt5(bid=2002.0, ask=2002.2)  # bid already below 2003 lock SL
        out, updates, emit = self._run(
            trade, mt5, env={"PINE_LOCK_SYNC": "1", "LOCK_ENABLE": "1"}, hit=False
        )
        self.assertEqual(out.get("bot_lock_state"), "locked")
        self.assertEqual(out.get("bot_lock_source"), "pine")
        mt5.set_sl.assert_not_called()
        mt5.safe_close_position.assert_called_once_with(99)
        lock_events = [c for c in emit.call_args_list if c.args[1] == "lock"]
        self.assertEqual(lock_events[0].kwargs["data"]["source"], "pine")

    def test_no_fallback_when_pine_not_locked(self) -> None:
        trade = _trade(lock_state="none")
        mt5 = _mt5(bid=2005.0)
        out, updates, emit = self._run(
            trade, mt5, env={"PINE_LOCK_SYNC": "1", "LOCK_ENABLE": "1"}, hit=False
        )
        self.assertEqual((out.get("bot_lock_state") or "none"), "none")
        mt5.set_sl.assert_not_called()
        mt5.safe_close_position.assert_not_called()
        self.assertFalse([c for c in emit.call_args_list if c.args[1] == "lock"])

    def test_disabled_env_skips_pine_fallback(self) -> None:
        trade = _trade(lock_state="locked")
        mt5 = _mt5(bid=2005.0)
        out, updates, emit = self._run(
            trade, mt5, env={"PINE_LOCK_SYNC": "0", "LOCK_ENABLE": "1"}, hit=False
        )
        self.assertEqual((out.get("bot_lock_state") or "none"), "none")
        mt5.set_sl.assert_not_called()

    def test_m1_hit_uses_source_m1(self) -> None:
        trade = _trade(lock_state="none")
        mt5 = _mt5(bid=2005.0, ask=2005.2)
        out, updates, emit = self._run(
            trade, mt5, env={"PINE_LOCK_SYNC": "1", "LOCK_ENABLE": "1"}, hit=True
        )
        self.assertEqual(out.get("bot_lock_state"), "locked")
        self.assertEqual(out.get("bot_lock_source"), "m1")
        mt5.set_sl.assert_called_once()
        lock_events = [c for c in emit.call_args_list if c.args[1] == "lock"]
        self.assertEqual(lock_events[0].kwargs["data"]["source"], "m1")
        self.assertNotIn("pine_lock_sl", lock_events[0].kwargs["data"])


if __name__ == "__main__":
    unittest.main()
