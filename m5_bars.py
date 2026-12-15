"""Log-only: write closed broker M5 bars to Supabase `m5_bars` (housekeep).

No entry-path / order_send / lock / exit behaviour. G1/G2 are computed offline
from this table. Rollback: M5_BARS_LOG=0.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger("xaubot.m5_bars")

_TF_M5 = 5
_M5 = timedelta(minutes=5)
_LOOKBACK_FIRST = timedelta(hours=48)
_OVERLAP = timedelta(minutes=10)
_LOG_EVERY_WRITES = 12  # ~1 hour at HOUSEKEEP_SEC≈55

# In-memory cursor: last bar_utc successfully upserted this process.
_last_bar_utc: datetime | None = None
_write_count: int = 0
_backfill_logged: bool = False


def reset() -> None:
    """Clear module state (tests)."""
    global _last_bar_utc, _write_count, _backfill_logged
    _last_bar_utc = None
    _write_count = 0
    _backfill_logged = False


def _enabled() -> bool:
    raw = (os.getenv("M5_BARS_LOG", "1") or "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def step(
    db_call: Callable[[str, list[dict[str, Any]]], Any],
    mt5: Any,
    symbol: str,
    now_utc: datetime,
) -> None:
    """Fetch closed M5 bars and upsert new ones via db_call(op, rows). Never raises.

    `db_call` is wired in bot as:
        lambda name, rows: _sb_call(
            name,
            lambda: db.table("m5_bars").upsert(rows, on_conflict="bar_utc").execute(),
        )
    """
    global _last_bar_utc, _write_count, _backfill_logged
    try:
        if not _enabled():
            return

        now = _as_utc(now_utc)
        first_run = _last_bar_utc is None
        if first_run:
            start = now - _LOOKBACK_FIRST
        else:
            start = _last_bar_utc - _OVERLAP  # type: ignore[operator]

        off = mt5.server_utc_offset(symbol)
        rates = mt5.copy_rates(symbol, _TF_M5, start, now)
        if not rates:
            return

        rows: list[dict[str, Any]] = []
        newest: datetime | None = None
        for r in rates:
            # Same conversion as MT5Client.m1_bars_since / range_live:
            # bar.time is broker-server clock (unix-shaped).
            bar_as_utc = datetime.fromtimestamp(int(r["time"]), tz=timezone.utc)
            bar_utc = (bar_as_utc - off).astimezone(timezone.utc)
            if bar_utc + _M5 > now:
                continue  # forming / not yet closed
            if _last_bar_utc is not None and bar_utc <= _last_bar_utc:
                continue
            # numpy structured rates and dicts both support r["field"].
            try:
                tick_volume = int(r["tick_volume"])
            except (KeyError, TypeError, ValueError):
                tick_volume = None
            try:
                spread = int(r["spread"])
            except (KeyError, TypeError, ValueError):
                spread = None
            rows.append(
                {
                    "bar_utc": bar_utc.isoformat(),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "tick_volume": tick_volume,
                    "spread": spread,
                    "symbol": symbol,
                }
            )
            if newest is None or bar_utc > newest:
                newest = bar_utc

        if not rows:
            return

        rows.sort(key=lambda row: row["bar_utc"])
        db_call("m5_bars_upsert", rows)

        _last_bar_utc = newest
        _write_count += 1

        if first_run and not _backfill_logged:
            log.info(
                "M5Bars backfill n=%s from=%s to=%s",
                len(rows),
                rows[0]["bar_utc"],
                rows[-1]["bar_utc"],
            )
            _backfill_logged = True
        elif _write_count % _LOG_EVERY_WRITES == 0:
            log.info(
                "M5Bars wrote=%s last=%s",
                len(rows),
                _last_bar_utc.isoformat() if _last_bar_utc else None,
            )
    except Exception:
        log.exception("m5_bars.step failed")
