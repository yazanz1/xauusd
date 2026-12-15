"""Copy wick_strategy (+60) signals from Supabase into MT5 (VPS / local).

Flow each poll:
1) open new signals (market + SL/TP)
2) manage 40/30 bot lock on open tickets (none → locked same poll, M1)
3) sync open tickets (floating / close → Supabase)
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from supabase import Client, ClientOptions, create_client

import atr15
import bot_events
import filters_live
import m5_bars
import range_live
from bot1_filters import active_filters, run_filters
from gann import sync_gann_levels
from lock import manage_lock, resolve_exit_reason
from logging_setup import bot_start_banner, git_commit_short, setup_logging
from lot_mult import lot_mult
from mt5_client import MT5Client, MT5Error
from preopen import preopen_check
from sessions import SessionManager
from statics import sync_daily_statics


def _filter_mode(name: str, default: str = "off") -> str:
    raw = (os.getenv(name) or default).strip().lower()
    return raw if raw in ("off", "shadow", "block") else default


def _parse_color_set(raw: str | None) -> set[str]:
    return {p.strip().lower() for p in (raw or "").split(",") if p.strip()}


def _emit_shadow_filters(
    *,
    trade_id: Any,
    color: str,
    direction: str,
    trade: dict[str, Any],
    mintp_mode: str,
    mintp_usd: float,
    td: float | None,
    small: bool | None,
    far_mode: str,
    far_max: float,
    fd: float | None,
    far: bool | None,
    atr15_mode: str,
    atr15_lo: float,
    atr15_hi: float,
    a15: float | None,
    mid: bool | None,
    rangev_mode: str = "off",
    rangev_lo: float = 0.75,
    rangev_hi: float = 1.25,
    sofar: float | None = None,
    range_v: float | None = None,
    ratio: float | None = None,
    rv: bool | None = None,
) -> None:
    """INFO + bot_events for shadow modes on successfully opened rows only."""
    tid = str(trade_id)
    if mintp_mode == "shadow" and small is not None:
        would = 1 if small else 0
        msg = (
            f"ShadowFilter mintp trade={tid} color={color} "
            f"tp_dist={td if td is not None else 'none'} would_block={would}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "shadow_filter",
            msg,
            trade_id=tid,
            data={
                "filter": "mintp",
                "tp_dist": round(td, 3) if td is not None else None,
                "would_block": would,
                "usd": mintp_usd,
            },
        )
    if far_mode == "shadow" and far is not None:
        level = trade.get("broken_level")
        entry = trade.get("entry")
        would = 1 if far else 0
        msg = (
            f"ShadowFilter far trade={tid} color={color} dir={direction} "
            f"entry={entry} level={level} dist={fd if fd is not None else 'none'} "
            f"would_block={would}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "shadow_filter",
            msg,
            trade_id=tid,
            data={
                "filter": "far",
                "color": color,
                "dist": round(fd, 3) if fd is not None else None,
                "would_block": would,
                "max_usd": far_max,
            },
        )
    if atr15_mode == "shadow" and mid is not None:
        would = 1 if mid else 0
        msg = (
            f"ShadowFilter atr15 trade={tid} color={color} "
            f"atr15={a15 if a15 is not None else 'none'} "
            f"lo={atr15_lo} hi={atr15_hi} would_block={would}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "shadow_filter",
            msg,
            trade_id=tid,
            data={
                "filter": "atr15",
                "atr15": round(float(a15), 3) if a15 is not None else None,
                "would_block": would,
                "lo": atr15_lo,
                "hi": atr15_hi,
            },
        )
    if rangev_mode == "shadow" and rv is not None:
        would = 1 if rv else 0
        sofar_r = round(float(sofar), 3) if sofar is not None else None
        v_r = round(float(range_v), 3) if range_v is not None else None
        ratio_r = round(float(ratio), 4) if ratio is not None else None
        msg = (
            f"ShadowFilter rangev trade={tid} color={color} "
            f"sofar={sofar_r if sofar_r is not None else 'none'} "
            f"v={v_r if v_r is not None else 'none'} "
            f"ratio={ratio_r if ratio_r is not None else 'none'} "
            f"lo={rangev_lo} hi={rangev_hi} would_block={would}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "shadow_filter",
            msg,
            trade_id=tid,
            data={
                "filter": "rangev",
                "sofar": sofar_r,
                "v": v_r,
                "ratio": ratio_r,
                "lo": rangev_lo,
                "hi": rangev_hi,
                "would_block": would,
            },
        )

TABLE = "wick_strategy"
RANGE_TABLE = "range_live"
# Per-trade range context written with the fill payload (sql/range_live_10-12.sql).
RANGE_TAG_KEYS = (
    "range_server_day",
    "range_calc_at",
    "range_day_high",
    "range_day_low",
    "range_sofar",
    "range_v",
    "range_atr_d",
    "range_adr_d",
    "range_ratio",
    "range_on",
    "range_ib",
    "shadow_rangev",
)
MAGIC = 260860
DEAL_ENTRY_OUT = 1
DEAL_ENTRY_INOUT = 2
TRACK_DAYS = 7
DATE_TZ = ZoneInfo("Asia/Jerusalem")

# Official MetaTrader5 DEAL_REASON_* values (verified against package constants).
EXIT_REASONS = {
    0: "client",
    1: "mobile",
    2: "web",
    3: "expert",
    4: "sl",
    5: "tp",
    6: "so",
}

log = logging.getLogger("xaubot")

# Active cycle stats for _sb_call query counting (single-threaded bot).
_active_timing: "CycleTiming | None" = None


@dataclass
class CycleTiming:
    fetch_new_ms: float = 0.0
    preopen_ms: float = 0.0
    order_ms: float = 0.0
    lock_ms: float = 0.0
    exit_sync_ms: float = 0.0
    n_queries: int = 0
    opened: bool = False
    # In-memory: open copied rows we still manage (avoids Supabase when idle).
    # Not part of bot_events payload.

    def data(self, total_ms: float) -> dict[str, Any]:
        known = (
            self.fetch_new_ms
            + self.preopen_ms
            + self.order_ms
            + self.lock_ms
            + self.exit_sync_ms
        )
        other = max(0.0, total_ms - known)
        return {
            "total_ms": round(total_ms, 1),
            "fetch_new_ms": round(self.fetch_new_ms, 1),
            "preopen_ms": round(self.preopen_ms, 1),
            "order_ms": round(self.order_ms, 1),
            "lock_ms": round(self.lock_ms, 1),
            "exit_sync_ms": round(self.exit_sync_ms, 1),
            "other_ms": round(other, 1),
            "n_queries": self.n_queries,
        }


@dataclass
class Mt5LinkWatch:
    """Track broker disconnect / reconnect for bot_events."""

    disconnected: bool = False
    since: float | None = None
    attempt: int = 0

    def note_down(self) -> None:
        if not self.disconnected:
            self.disconnected = True
            self.since = time.monotonic()
            self.attempt = 1
            bot_events.emit(
                "WARNING",
                "mt5_disconnect",
                "MT5 broker link down",
                data={"attempt": self.attempt},
            )
        else:
            self.attempt += 1
            bot_events.emit(
                "WARNING",
                "mt5_disconnect",
                "MT5 broker link still down",
                data={"attempt": self.attempt},
            )

    def note_up(self) -> None:
        if not self.disconnected:
            return
        dur = (time.monotonic() - self.since) if self.since is not None else 0.0
        bot_events.emit(
            "INFO",
            "mt5_reconnect",
            f"MT5 broker link restored after {dur:.1f}s",
            data={"down_sec": round(dur, 1), "attempts": self.attempt},
        )
        self.disconnected = False
        self.since = None
        self.attempt = 0


def env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None or value == "":
        raise SystemExit(f"Missing required env var: {name}")
    return value


def env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def connect_supabase() -> Client:
    timeout_sec = env_float("SUPABASE_TIMEOUT_SEC", 10.0)
    return create_client(
        env("SUPABASE_URL"),
        env("SUPABASE_SERVICE_ROLE_KEY"),
        options=ClientOptions(postgrest_client_timeout=timeout_sec),
    )


def _sb_call(name: str, fn):
    """Run a Supabase call; on timeout/network error log WARNING and re-raise."""
    global _active_timing
    if _active_timing is not None:
        _active_timing.n_queries += 1
    try:
        return fn()
    except Exception as exc:
        err = str(exc).lower()
        if "timeout" in err or "timed out" in err or type(exc).__name__ in (
            "TimeoutException",
            "ReadTimeout",
            "ConnectTimeout",
            "WriteTimeout",
            "PoolTimeout",
        ):
            log.warning("Supabase timeout op=%s: %s", name, exc)
            bot_events.emit(
                "WARNING",
                "timeout",
                f"supabase timeout op={name}",
                data={"op": name, "error": str(exc)[:300]},
            )
        raise


def _is_market_closed(result: Any) -> bool:
    ret = getattr(result, "retcode", None)
    if ret == 10018:
        return True
    blob = f"{getattr(result, 'error', '')} {getattr(result, 'comment', '')}".lower()
    return "market closed" in blob or "retcode=10018" in blob


def _is_no_network(result: Any) -> bool:
    ret = getattr(result, "retcode", None)
    if ret == 10031:
        return True
    blob = f"{getattr(result, 'error', '')} {getattr(result, 'comment', '')}".lower()
    return "10031" in blob or "network connection" in blob


def fetch_new_signals(db: Client) -> list[dict[str, Any]]:
    """Open journal rows not yet claimed/skipped (copied_at still null)."""

    def _run():
        return (
            db.table(TABLE)
            .select("*")
            .eq("status", "open")
            .is_("mt5_ticket", "null")
            .is_("copied_at", "null")
            .order("created_at")
            .execute()
        )

    result = _sb_call("fetch_new_signals", _run)
    return result.data or []


def fetch_trade_by_id(db: Client, trade_id: str) -> dict[str, Any] | None:
    result = _sb_call(
        "fetch_trade_by_id",
        lambda: db.table(TABLE).select("*").eq("id", trade_id).limit(1).execute(),
    )
    rows = result.data or []
    return rows[0] if rows else None


def _attach_bot_seen(
    trade: dict[str, Any],
    payload: dict[str, Any],
    seen_at: str | None,
) -> dict[str, Any]:
    """Add bot_seen_at only if the row does not already have it (no overwrite)."""
    if seen_at and not trade.get("bot_seen_at"):
        payload = {**payload, "bot_seen_at": seen_at}
    return payload


def finalize_skip_signal(
    db: Client,
    trade: dict[str, Any],
    reason: str,
    *,
    bot_seen_at: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Mark signal handled without opening: copied_at set, ticket stays null.

    Does not overwrite an existing mt5_error that already explains another skip.
    Optional `extra` columns (e.g. tp_dist / far_dist) merge into the same UPDATE.
    """
    trade_id = trade["id"]
    now = iso(utcnow())
    payload: dict[str, Any] = {"copied_at": now, "updated_at": now}
    existing = (trade.get("mt5_error") or "").strip()
    if not existing:
        payload["mt5_error"] = reason[:500]
    if extra:
        payload.update(extra)
    payload = _attach_bot_seen(trade, payload, bot_seen_at)
    _sb_call(
        "finalize_skip_signal",
        lambda: db.table(TABLE)
        .update(payload)
        .eq("id", trade_id)
        .is_("mt5_ticket", "null")
        .execute(),
    )
    log.warning("Skip %s (final): %s", trade_id, reason)
    bot_events.emit(
        "WARNING",
        "preopen",
        reason,
        trade_id=str(trade_id),
        data={"result": "SKIP", "reason": reason[:200]},
    )


def same_bar_open(db: Client, trade: dict[str, Any]) -> bool:
    """True if another row already opened MT5 for the same entry_time + direction."""
    entry_time = trade.get("entry_time")
    direction = (trade.get("direction") or "").strip().lower()
    trade_id = trade.get("id")
    if not entry_time or direction not in ("long", "short") or not trade_id:
        return False
    try:
        result = _sb_call(
            "same_bar_open",
            lambda: db.table(TABLE)
            .select("id")
            .eq("entry_time", entry_time)
            .eq("direction", direction)
            .not_.is_("mt5_ticket", "null")
            .neq("id", trade_id)
            .limit(1)
            .execute(),
        )
        return bool(result.data)
    except Exception as exc:
        log.warning("same_bar_open failed: %s — treat as False", exc)
        return False


def fetch_open_copied(db: Client) -> list[dict[str, Any]]:
    """Rows the bot still owns: a ticket, no MT5 close yet, inside the last 7 Israel days.

    Webhook owns `status`. Do not filter on it — a journal close must not drop
    a live position (ticket 2057894665). Older rows without mt5_closed_at are
    left for resync, not the 5s loop.
    """
    cutoff = (datetime.now(DATE_TZ).date() - timedelta(days=TRACK_DAYS)).isoformat()

    def _run():
        return (
            db.table(TABLE)
            .select("*")
            .gte("date_idt", cutoff)
            .not_.is_("mt5_ticket", "null")
            .is_("mt5_closed_at", "null")
            .execute()
        )

    result = _sb_call("fetch_open_copied", _run)
    return result.data or []


def update_trade(db: Client, trade_id: str, payload: dict[str, Any]) -> None:
    payload = {**payload, "updated_at": iso(utcnow())}
    _sb_call(
        "update_trade",
        lambda: db.table(TABLE).update(payload).eq("id", trade_id).execute(),
    )


def claim_signal(db: Client, trade_id: str) -> bool:
    """Optimistic lock: set copied_at only if still null (blocks double-open).

    On open failure the caller MUST clear copied_at again so the row stays
    eligible for fetch_new_signals retry.
    """
    now = iso(utcnow())
    result = _sb_call(
        "claim_signal",
        lambda: db.table(TABLE)
        .update({"copied_at": now, "updated_at": now, "mt5_error": None})
        .eq("id", trade_id)
        .is_("mt5_ticket", "null")
        .is_("copied_at", "null")
        .execute(),
    )
    return bool(result.data)


def pip_size() -> float:
    return env_float("PIP_SIZE", 0.1)


def calc_pips(direction: str, entry: float | None, exit_price: float | None) -> float | None:
    if entry is None or exit_price is None:
        return None
    size = pip_size() or 0.1
    raw = (exit_price - entry) if direction == "long" else (entry - exit_price)
    return round(raw / size, 2)


def deal_exit_reason(reason: int) -> str:
    return EXIT_REASONS.get(reason, f"reason_{reason}")


def signal_age_ok(trade: dict[str, Any], max_age_sec: float) -> bool:
    if max_age_sec <= 0:
        return True
    created = parse_ts(trade.get("created_at"))
    if created is None:
        return True
    age = (utcnow() - created).total_seconds()
    return age <= max_age_sec


def slip_cap(signal_entry: float | None, stop: float | None, max_slip_usd: float, stop_frac: float) -> float:
    """Allowed slip: min(MAX_SLIP_USD, MAX_SLIP_STOP_FRAC × |entry − stop|).

    If entry/stop missing, fall back to the fixed USD cap only.
    """
    cap = max_slip_usd
    if signal_entry is not None and stop is not None and stop_frac > 0:
        relative = stop_frac * abs(signal_entry - stop)
        if relative > 0:
            cap = min(cap, relative)
    return cap


def slip_ok(
    mt5: MT5Client,
    symbol: str,
    side: str,
    signal_entry: float | None,
    max_slip: float,
) -> tuple[bool, float, float, float, float]:
    """Return (ok, live, slip, bid, ask). One tick — bid/ask kept for FeedGap after send."""
    tick = mt5.tick(symbol)
    bid = float(tick.bid)
    ask = float(tick.ask)
    live = ask if side == "buy" else bid
    if signal_entry is None or max_slip <= 0:
        return True, live, 0.0, bid, ask
    slip = abs(live - signal_entry)
    return slip <= max_slip, live, slip, bid, ask


def _feedgap_sg(direction: str) -> float:
    return 1.0 if direction == "long" else -1.0


def _feedgap_exit_level(
    trade: dict[str, Any],
    *,
    exit_price: float,
    tol: float = 0.05,
) -> tuple[str, float | None]:
    """Which journal level the broker close matches within tol. gap uses that price."""
    candidates: list[tuple[str, float | None]] = [
        ("orig_stop", to_float(trade.get("orig_stop"))),
        ("tp", to_float(trade.get("tp"))),
        ("bot_lock_sl", to_float(trade.get("bot_lock_sl"))),
    ]
    for name, price in candidates:
        if price is not None and abs(exit_price - price) <= tol:
            return name, price
    return "market", None


def _emit_feedgap_entry(
    *,
    trade_id: str,
    direction: str,
    pine_entry: float | None,
    bid: float,
    ask: float,
    entry_time: Any,
    ticket: int | None = None,
) -> None:
    """Log-only FeedGap phase=entry. Never raises."""
    try:
        if pine_entry is None:
            return
        sg = _feedgap_sg(direction)
        mid = (bid + ask) / 2.0
        gap_mid = sg * (mid - pine_entry)
        spread = ask - bid
        age_s = None
        et = parse_ts(entry_time)
        if et is not None:
            age_s = round((utcnow() - (et + timedelta(minutes=5))).total_seconds(), 1)
        msg = (
            f"FeedGap trade={trade_id} phase=entry pine_entry={pine_entry} "
            f"bid={bid} ask={ask} spread={spread} gap_mid={gap_mid} age_s={age_s}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "feed_gap",
            msg,
            trade_id=str(trade_id),
            ticket=ticket,
            data={
                "phase": "entry",
                "pine_entry": pine_entry,
                "bid": bid,
                "ask": ask,
                "spread": spread,
                "gap_mid": gap_mid,
                "age_s": age_s,
            },
        )
    except Exception:
        log.debug("FeedGap entry log failed", exc_info=True)


def _emit_feedgap_exit(
    trade: dict[str, Any],
    *,
    mt5_reason: str,
    mt5_close: float,
    exit_reason: str,
    ticket: int | None = None,
) -> None:
    """Log-only FeedGap phase=exit. Never raises."""
    try:
        trade_id = str(trade.get("id") or "")
        direction = (trade.get("direction") or "").lower()
        sg = _feedgap_sg(direction) if direction in ("long", "short") else 1.0
        level, level_price = _feedgap_exit_level(trade, exit_price=mt5_close)
        gap_level = None if level_price is None else sg * (mt5_close - level_price)
        pine_status = trade.get("status")
        pine_reason = trade.get("exit_reason")
        msg = (
            f"FeedGap trade={trade_id} phase=exit mt5_reason={mt5_reason} "
            f"mt5_close={mt5_close} pine_status={pine_status} pine_reason={pine_reason} "
            f"level={level} gap_level={gap_level}"
        )
        log.info(msg)
        bot_events.emit(
            "INFO",
            "feed_gap",
            msg,
            trade_id=trade_id or None,
            ticket=ticket,
            data={
                "phase": "exit",
                "mt5_reason": mt5_reason,
                "mt5_close": mt5_close,
                "pine_status": pine_status,
                "pine_reason": pine_reason,
                "level": level,
                "gap_level": gap_level,
                "mt5_exit_reason": exit_reason,
            },
        )
    except Exception:
        log.debug("FeedGap exit log failed", exc_info=True)


def stops_distance_ok(mt5: MT5Client, symbol: str, side: str, price: float, sl: float, tp: float) -> bool:
    min_dist = mt5.min_stop_distance(symbol)
    if min_dist <= 0:
        return True
    if side == "buy":
        return (price - sl) >= min_dist and (tp - price) >= min_dist
    return (sl - price) >= min_dist and (price - tp) >= min_dist


def _range_active() -> bool:
    """False only when RANGE_LIVE=0 and RANGEV_MODE=off (full rollback: no range_live calls)."""
    return env_bool("RANGE_LIVE", True) or _filter_mode("RANGEV_MODE", "shadow") != "off"


def _rangev_eval(
    cutoff: datetime | None,
    lo: float,
    hi: float,
) -> tuple[tuple[float, float] | None, float | None, float | None, float | None, bool | None]:
    """RANGEV inputs at the cut-off from the range_live cache only (no MT5 / Supabase).

    Returns (ext, sofar, v, ratio, rv). All None when the cache does not reach the
    cut-off. Never raises — a range_live problem must not stop an open.
    """
    try:
        ext = range_live.extremes_until(cutoff)
        if ext is None:
            return None, None, None, None, None
        sofar = ext[0] - ext[1]
        v = range_live.v()
        ratio = filters_live.range_ratio(sofar, v)
        return ext, sofar, v, ratio, filters_live.is_rangev(ratio, lo, hi)
    except Exception:
        log.exception("rangev eval failed")
        return None, None, None, None, None


def _range_tags(
    cutoff: datetime | None,
    ext: tuple[float, float] | None,
    sofar: float | None,
    v: float | None,
    ratio: float | None,
    rv: bool | None,
) -> dict[str, Any]:
    """range_* columns + shadow_rangev for one trade. All None without a cache hit."""
    empty: dict[str, Any] = dict.fromkeys(RANGE_TAG_KEYS)
    if cutoff is None or ext is None:
        return empty

    def r3(value: float | None) -> float | None:
        return round(float(value), 3) if value is not None else None

    try:
        on_range, ib_range = range_live.on_ib_until(cutoff)
        atr_d, adr_d, _ = range_live.daily()
        day = range_live.current_day()
        return {
            "range_server_day": day.isoformat() if day is not None else None,
            "range_calc_at": iso(cutoff),
            "range_day_high": r3(ext[0]),
            "range_day_low": r3(ext[1]),
            "range_sofar": r3(sofar),
            "range_v": r3(v),
            "range_atr_d": r3(atr_d),
            "range_adr_d": r3(adr_d),
            "range_ratio": round(float(ratio), 4) if ratio is not None else None,
            "range_on": r3(on_range),
            "range_ib": r3(ib_range),
            "shadow_rangev": rv,
        }
    except Exception:
        log.exception("range tags failed")
        return empty


def open_signal(
    db: Client,
    mt5: MT5Client,
    trade: dict[str, Any],
    *,
    timing: CycleTiming | None = None,
    link_watch: Mt5LinkWatch | None = None,
) -> bool:
    """Attempt to open one signal. Returns True if an MT5 position was opened."""
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
    lot_size = env_float("LOT_SIZE", 0.01)
    max_age = env_float("MAX_AGE_SEC", 180)
    max_slip_usd = env_float("MAX_SLIP_USD", 1.5)
    slip_stop_frac = env_float("MAX_SLIP_STOP_FRAC", 0.20)
    max_open = env_int("MAX_OPEN", 6)
    dry_run = env_bool("DRY_RUN", False)

    direction = (trade.get("direction") or "").lower()
    stop = to_float(trade.get("stop"))
    tp = to_float(trade.get("tp"))
    signal_entry = to_float(trade.get("entry"))
    trade_id = trade["id"]

    # In-memory first sight — written only with a later DB update (never alone before send).
    seen_at = None if trade.get("bot_seen_at") else iso(utcnow())

    if direction not in ("long", "short"):
        finalize_skip_signal(
            db, trade, f"invalid direction: {direction}", bot_seen_at=seen_at
        )
        return False
    if stop is None or tp is None:
        finalize_skip_signal(db, trade, "missing stop or tp", bot_seen_at=seen_at)
        return False

    color = (trade.get("color") or "").strip().lower()
    mintp_mode = _filter_mode("MINTP_MODE", "off")
    mintp_usd = env_float("MINTP_USD", 5.0)
    far_mode = _filter_mode("FAR_MODE", "off")
    far_max = env_float("FAR_MAX_USD", 5.0)
    far_colors = _parse_color_set(os.getenv("FAR_COLORS", "london,ny"))
    atr15_mode = _filter_mode("ATR15_MODE", "off")
    atr15_lo = env_float("ATR15_LO", 13.0)
    atr15_hi = env_float("ATR15_HI", 18.7)
    rangev_mode = _filter_mode("RANGEV_MODE", "shadow")
    rangev_lo = env_float("RANGEV_LO", 0.75)
    rangev_hi = env_float("RANGEV_HI", 1.25)
    range_active = _range_active()

    td = filters_live.tp_dist(trade)
    if td is None:
        log.warning("Filter mintp: missing tp/entry for %s", trade_id)
    small = filters_live.is_mintp(td, mintp_usd)
    if mintp_mode == "block" and small is True:
        extra = {"tp_dist": round(td, 3)} if td is not None else None
        finalize_skip_signal(
            db,
            trade,
            f"min_tp dist={td:.2f}",
            bot_seen_at=seen_at,
            extra=extra,
        )
        log.info(
            "Filter mintp BLOCK trade=%s color=%s tp_dist=%s",
            trade_id,
            color,
            f"{td:.2f}" if td is not None else "none",
        )
        return False

    ctx = {
        "now": parse_ts(trade.get("created_at")) or utcnow(),
        "same_bar_open": same_bar_open(db, trade),
    }
    filt = run_filters(trade, active_filters(), context=ctx)
    if not filt.allowed:
        finalize_skip_signal(
            db, trade, filt.reason or "filter blocked", bot_seen_at=seen_at
        )
        return False

    if not signal_age_ok(trade, max_age):
        finalize_skip_signal(
            db, trade, f"signal too old (> {max_age}s)", bot_seen_at=seen_at
        )
        return False

    # Temporary deferrals: write mt5_error only — leave copied_at null so retry works.
    open_now = len(mt5.positions(symbol=symbol, magic=MAGIC))
    if open_now >= max_open:
        update_trade(
            db,
            trade_id,
            _attach_bot_seen(
                trade,
                {"mt5_error": f"max open positions reached ({max_open})"},
                seen_at,
            ),
        )
        log.warning("Defer %s: max open %s (copied_at stays null)", trade_id, max_open)
        return False

    side = "buy" if direction == "long" else "sell"
    max_slip = slip_cap(signal_entry, stop, max_slip_usd, slip_stop_frac)
    ok_slip, live, slip, feed_bid, feed_ask = slip_ok(
        mt5, symbol, side, signal_entry, max_slip
    )
    if not ok_slip:
        update_trade(
            db,
            trade_id,
            _attach_bot_seen(
                trade,
                {
                    "mt5_error": (
                        f"slip {slip:.2f} > max {max_slip:.2f} "
                        f"(cap=min({max_slip_usd:.2f}, {slip_stop_frac:.0%}×|entry-stop|); "
                        f"live={live}, signal={signal_entry})"
                    )
                },
                seen_at,
            ),
        )
        log.warning("Defer %s: slip %.2f > %.2f (copied_at stays null)", trade_id, slip, max_slip)
        return False

    if not stops_distance_ok(mt5, symbol, side, live, stop, tp):
        update_trade(
            db,
            trade_id,
            _attach_bot_seen(
                trade,
                {"mt5_error": "SL/TP too close for broker stops level"},
                seen_at,
            ),
        )
        log.warning("Defer %s: stops too close (copied_at stays null)", trade_id)
        return False

    fd = filters_live.far_dist(trade)
    if fd is None:
        log.warning("Filter far: missing broken_level/entry/direction for %s", trade_id)
    far = filters_live.is_far(color, fd, far_colors, far_max)
    if far_mode == "block" and far is True:
        extra = {"far_dist": round(fd, 3)} if fd is not None else None
        finalize_skip_signal(
            db,
            trade,
            f"far_close dist={fd:.2f}",
            bot_seen_at=seen_at,
            extra=extra,
        )
        log.info(
            "Filter far BLOCK trade=%s color=%s far_dist=%s",
            trade_id,
            color,
            f"{fd:.2f}" if fd is not None else "none",
        )
        return False

    entry_ts = parse_ts(trade.get("entry_time"))
    a15 = atr15.get(entry_ts)
    mid = filters_live.is_atr_mid(a15, atr15_lo, atr15_hi)
    if atr15_mode == "block" and mid is True:
        finalize_skip_signal(
            db,
            trade,
            f"atr15_mid atr={a15:.2f}",
            bot_seen_at=seen_at,
            extra={"atr15": round(float(a15), 3)} if a15 is not None else None,
        )
        log.info(
            "Filter atr15 BLOCK trade=%s color=%s atr15=%s",
            trade_id,
            color,
            f"{a15:.2f}" if a15 is not None else "none",
        )
        return False

    # RANGEV: range so far / V at the signal bar close (entry_time + 5 min).
    # Cache only — no MT5 call before order_send. Cache miss → computed after the fill.
    range_cutoff = entry_ts + timedelta(minutes=5) if entry_ts is not None else None
    ext = sofar = range_v = ratio = rv = None
    if range_active:
        ext, sofar, range_v, ratio, rv = _rangev_eval(range_cutoff, rangev_lo, rangev_hi)
    if rangev_mode == "block" and rv is True:
        finalize_skip_signal(
            db,
            trade,
            f"rangev ratio={ratio:.2f}",
            bot_seen_at=seen_at,
            extra=_range_tags(range_cutoff, ext, sofar, range_v, ratio, rv),
        )
        log.info(
            "Filter rangev BLOCK trade=%s color=%s ratio=%.2f",
            trade_id,
            color,
            ratio,
        )
        return False

    open_locked = False
    open_sl = stop
    preopen_enabled = env_bool("PREOPEN_CHECK", True)
    preopen_mode = (os.getenv("PREOPEN_MODE") or "block").strip().lower()
    if preopen_mode not in ("block", "shadow"):
        preopen_mode = "block"

    if preopen_enabled:
        t_pre = time.monotonic()
        pre = preopen_check(
            trade,
            mt5,
            symbol=symbol,
            fetch_by_id=lambda tid, _db=db: fetch_trade_by_id(_db, tid),
        )
        if timing is not None:
            timing.preopen_ms += (time.monotonic() - t_pre) * 1000.0
        if pre.trade is not None:
            trade = pre.trade
            stop = to_float(trade.get("orig_stop")) or to_float(trade.get("stop")) or stop
            tp = to_float(trade.get("tp")) or tp
            signal_entry = to_float(trade.get("entry")) or signal_entry
            direction = (trade.get("direction") or direction).lower()
            side = "buy" if direction == "long" else "sell"
            open_sl = stop

        if pre.result.startswith("SKIP_"):
            if preopen_mode == "shadow":
                log.info(
                    "PreOpen shadow would %s for %s — opening anyway",
                    pre.result,
                    trade_id,
                )
                bot_events.emit(
                    "INFO",
                    "preopen",
                    f"shadow would {pre.result}",
                    trade_id=str(trade_id),
                    data={"result": pre.result, "mode": "shadow"},
                )
            else:
                finalize_skip_signal(
                    db, trade, pre.reason or pre.result, bot_seen_at=seen_at
                )
                return False
        elif pre.result == "OPEN_LOCKED" and preopen_mode == "block":
            lock_sl = pre.lock_sl
            if lock_sl is None:
                log.info("PreOpen OPEN_LOCKED %s without lock_sl — open with journal stop", trade_id)
            else:
                lock_sl = float(mt5.normalize_price(lock_sl, symbol))
                # Re-check live vs lock30: may have crossed since preopen M1 scan.
                tick_now = mt5.tick(symbol)
                bid_now, ask_now = float(tick_now.bid), float(tick_now.ask)
                if direction == "long" and bid_now <= lock_sl:
                    finalize_skip_signal(
                        db, trade, "skip: lock already passed", bot_seen_at=seen_at
                    )
                    return False
                if direction == "short" and ask_now >= lock_sl:
                    finalize_skip_signal(
                        db, trade, "skip: lock already passed", bot_seen_at=seen_at
                    )
                    return False
                # Distance for placing SL uses fill side (ask for buy / bid for sell).
                price_now = ask_now if direction == "long" else bid_now
                min_dist = float(mt5.min_stop_distance(symbol))
                gap = (price_now - lock_sl) if direction == "long" else (lock_sl - price_now)
                if min_dist > 0 and gap < min_dist:
                    # Broker would reject lock30 SL — open with orig stop; manage_lock next poll.
                    open_locked = False
                    open_sl = stop
                    log.info(
                        "PreOpen OPEN_LOCKED %s lock30=%s gap=%.2f < min_dist=%.2f "
                        "— open with orig stop; manage_lock next poll",
                        trade_id,
                        lock_sl,
                        gap,
                        min_dist,
                    )
                else:
                    open_locked = True
                    open_sl = lock_sl
                    log.info(
                        "PreOpen OPEN_LOCKED %s — open with SL=%s (lock 30%%)",
                        trade_id,
                        open_sl,
                    )
            bot_events.emit(
                "INFO",
                "preopen",
                "OPEN_LOCKED",
                trade_id=str(trade_id),
                data={"result": "OPEN_LOCKED", "lock_sl": pre.lock_sl, "open_locked": open_locked},
            )
        elif pre.result == "OPEN_LOCKED" and preopen_mode == "shadow":
            log.info(
                "PreOpen shadow would OPEN_LOCKED for %s (lock_sl=%s) — opening with journal stop",
                trade_id,
                pre.lock_sl,
            )
            bot_events.emit(
                "INFO",
                "preopen",
                "shadow OPEN_LOCKED",
                trade_id=str(trade_id),
                data={"result": "OPEN_LOCKED", "mode": "shadow", "lock_sl": pre.lock_sl},
            )

    mult = lot_mult(trade.get("lot_mult"))
    volume = mt5.normalize_volume(lot_size * mult, symbol)
    log.info(
        "Open %s lot=%s (LOT_SIZE=%s × lot_mult=%s)",
        trade_id,
        volume,
        lot_size,
        mult,
    )

    if dry_run:
        update_trade(
            db,
            trade_id,
            _attach_bot_seen(
                trade,
                {
                    "mt5_error": (
                        f"DRY_RUN would {side} {symbol} lots={volume} live={live} "
                        f"sl={open_sl} tp={tp} slip={slip:.2f}"
                        + (" open_locked=1" if open_locked else "")
                    )
                },
                seen_at,
            ),
        )
        log.info(
            "DRY_RUN %s %s live=%s sl=%s tp=%s slip=%.2f open_locked=%s",
            side,
            symbol,
            live,
            open_sl,
            tp,
            slip,
            open_locked,
        )
        return False

    if not claim_signal(db, trade_id):
        log.info("Skip %s: already claimed by another worker", trade_id)
        return False

    # In memory until the post-fill (or failure) write — never a standalone UPDATE.
    order_sent_at = None if trade.get("bot_order_sent_at") else iso(utcnow())

    t_ord = time.monotonic()
    result = mt5.open_market(
        symbol,
        side,
        volume,
        sl=open_sl,
        tp=tp,
        comment=f"wick:{trade_id[:8]}",
        magic=MAGIC,
    )
    if timing is not None:
        timing.order_ms += (time.monotonic() - t_ord) * 1000.0

    # FeedGap entry: tick from slip_ok (before send); log after order_send returns.
    _emit_feedgap_entry(
        trade_id=str(trade_id),
        direction=direction,
        pine_entry=signal_entry,
        bid=feed_bid,
        ask=feed_ask,
        entry_time=trade.get("entry_time"),
        ticket=int(result.ticket) if result.ticket else None,
    )

    def _fail_payload(base: dict[str, Any]) -> dict[str, Any]:
        out = _attach_bot_seen(trade, base, seen_at)
        if order_sent_at and not trade.get("bot_order_sent_at"):
            out["bot_order_sent_at"] = order_sent_at
        return out

    if not result.ok:
        err = (result.error or result.comment or "")[:500]
        if _is_no_network(result) and link_watch is not None:
            link_watch.note_down()
        if _is_market_closed(result):
            # Keep claim (copied_at) — no retry while market is closed.
            update_trade(
                db,
                trade_id,
                _fail_payload({"mt5_error": err or "retcode=10018 Market closed"}),
            )
            log.error("Open aborted %s — market closed, no retry: %s", trade_id, err)
            bot_events.emit(
                "ERROR",
                "error",
                f"market closed: {err}",
                trade_id=str(trade_id),
                data={"error": err, "retcode": getattr(result, "retcode", None)},
            )
            return False
        # Release claim so fetch_new_signals can retry (copied_at must stay null).
        update_trade(
            db,
            trade_id,
            _fail_payload({"mt5_error": err, "copied_at": None}),
        )
        log.error("Open failed %s — released claim: %s", trade_id, err)
        bot_events.emit(
            "ERROR",
            "error",
            f"open failed: {err}",
            trade_id=str(trade_id),
            data={"error": err, "retcode": getattr(result, "retcode", None)},
        )
        return False

    filled_at = iso(utcnow())
    ticket = int(result.ticket or 0)
    fill_price = result.price
    if fill_price is None:
        tick = mt5.tick(symbol)
        fill_price = tick.ask if side == "buy" else tick.bid
    fill_price = mt5.normalize_price(fill_price, symbol)

    # One post-fill ATR refresh if cache miss (never before order_send).
    if a15 is None:
        try:
            atr15.refresh(mt5, symbol)
            a15 = atr15.get(entry_ts)
            mid = filters_live.is_atr_mid(a15, atr15_lo, atr15_hi)
        except Exception:
            log.exception("atr15 post-fill refresh failed for %s", trade_id)

    # One post-fill range refresh if the cache did not reach the cut-off (never before order_send).
    if range_active and ext is None and range_cutoff is not None:
        try:
            now_fill = utcnow()
            if range_live.needs_daily_refresh(now_fill):
                range_live.refresh_daily(mt5, symbol, now_fill)
            range_live.refresh_intraday(mt5, symbol, now_fill)
            ext, sofar, range_v, ratio, rv = _rangev_eval(range_cutoff, rangev_lo, rangev_hi)
        except Exception:
            log.exception("range_live post-fill refresh failed for %s", trade_id)

    payload = {
        "mt5_ticket": ticket,
        "copied_at": iso(utcnow()),
        "mt5_error": None,
        "mt5_fill_price": fill_price,
        "bot_filled_at": filled_at,
        "stop": result.sl if result.sl is not None else open_sl,
        "tp": result.tp if result.tp is not None else tp,
        "bot_lock_state": "locked" if open_locked else "none",
        "bot_lock_sl": (result.sl if result.sl is not None else open_sl) if open_locked else None,
        "bot_lock_pend_bar_time": None,
        "orig_stop": stop,
        "tp_dist": round(td, 3) if td is not None else None,
        "far_dist": round(fd, 3) if fd is not None else None,
        "shadow_far": far,
        "atr15": round(float(a15), 3) if a15 is not None else None,
        "shadow_atr15": mid,
    }
    if range_active:
        payload.update(_range_tags(range_cutoff, ext, sofar, range_v, ratio, rv))
    payload = _attach_bot_seen(trade, payload, seen_at)
    if order_sent_at and not trade.get("bot_order_sent_at"):
        payload["bot_order_sent_at"] = order_sent_at
    try:
        update_trade(db, trade_id, payload)
    except Exception:
        # Columns may be missing until SQL migrations run.
        for key in (
            "mt5_fill_price",
            "bot_filled_at",
            "bot_seen_at",
            "bot_order_sent_at",
            "bot_lock_state",
            "bot_lock_sl",
            "bot_lock_pend_bar_time",
            "orig_stop",
            "tp_dist",
            "far_dist",
            "shadow_far",
            "atr15",
            "shadow_atr15",
            *RANGE_TAG_KEYS,
        ):
            payload.pop(key, None)
        update_trade(db, trade_id, payload)
        log.warning(
            "optional columns missing — apply sql/wick_bot_lock_columns.sql, "
            "sql/wick_filters_08-12.sql and sql/range_live_10-12.sql"
        )

    if timing is not None:
        timing.opened = True

    _emit_shadow_filters(
        trade_id=trade_id,
        color=color,
        direction=direction,
        trade=trade,
        mintp_mode=mintp_mode,
        mintp_usd=mintp_usd,
        td=td,
        small=small,
        far_mode=far_mode,
        far_max=far_max,
        fd=fd,
        far=far,
        atr15_mode=atr15_mode,
        atr15_lo=atr15_lo,
        atr15_hi=atr15_hi,
        a15=a15,
        mid=mid,
        rangev_mode=rangev_mode,
        rangev_lo=rangev_lo,
        rangev_hi=rangev_hi,
        sofar=sofar,
        range_v=range_v,
        ratio=ratio,
        rv=rv,
    )

    log.info(
        "Opened %s %s ticket=%s volume=%s fill=%s sl=%s tp=%s open_locked=%s",
        direction,
        symbol,
        ticket,
        result.volume,
        fill_price,
        result.sl,
        result.tp,
        open_locked,
    )
    bot_events.emit(
        "INFO",
        "open",
        f"opened ticket={ticket} fill={fill_price}",
        trade_id=str(trade_id),
        ticket=ticket,
        data={
            "fill": fill_price,
            "sl": result.sl,
            "tp": result.tp,
            "open_locked": open_locked,
            "volume": result.volume,
        },
    )
    return True


def history_deals_for(mt5: MT5Client, ticket: int, _copied_at: Any = None):
    """Deals belonging to this position ticket only (no time-window / order-id mixups)."""
    return mt5.history_deals_by_position(int(ticket))


def check_orphans(db: Client, mt5: MT5Client) -> None:
    """Log MT5 positions (our magic) that have no status=open row — do not auto-close."""
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
    tracked = {
        int(r["mt5_ticket"])
        for r in fetch_open_copied(db)
        if r.get("mt5_ticket") is not None
    }
    for pos in mt5.positions(symbol=symbol, magic=MAGIC):
        ticket = int(pos.ticket)
        if ticket not in tracked:
            log.error(
                "ORPHAN: position %s open in MT5 but not in the bot track "
                "(no mt5_ticket row with mt5_closed_at null in the last %s days)",
                ticket,
                TRACK_DAYS,
            )


def _pine_closed_ago_sec(trade: dict[str, Any]) -> float | None:
    """Seconds since webhook wrote closed status (updated_at only)."""
    if (trade.get("status") or "").strip().lower() != "closed":
        return None
    when = parse_ts(trade.get("updated_at"))
    if when is None:
        return None
    return max(0.0, (utcnow() - when).total_seconds())


def _opened_ago_sec(trade: dict[str, Any], pos: Any = None) -> float | None:
    """Seconds since MT5 open (copied_at, else position time)."""
    when = parse_ts(trade.get("copied_at"))
    if when is None and pos is not None:
        try:
            when = datetime.fromtimestamp(int(pos.time), tz=timezone.utc)
        except Exception:
            when = None
    if when is None:
        return None
    return max(0.0, (utcnow() - when).total_seconds())


def sync_trade(
    db: Client,
    mt5: MT5Client,
    trade: dict[str, Any],
    *,
    timing: CycleTiming | None = None,
    link_watch: Mt5LinkWatch | None = None,
) -> None:
    ticket = int(trade["mt5_ticket"])
    pos = mt5.get_position(ticket)
    dry_run = env_bool("DRY_RUN", False)
    pine_exit_sec = env_float("PINE_EXIT_SYNC_SEC", 3.0)
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")

    if pos is not None:
        # Pine already closed the journal but MT5 position still lives → sync close.
        pine_ago = _pine_closed_ago_sec(trade)
        opened_ago = _opened_ago_sec(trade, pos)
        if (
            pine_ago is not None
            and pine_ago > pine_exit_sec
            and (opened_ago is None or opened_ago >= pine_exit_sec)
        ):
            t_ex = time.monotonic()
            try:
                tick = mt5.tick(symbol)
                bid, ask = float(tick.bid), float(tick.ask)
            except Exception:
                bid = ask = 0.0
            log.info(
                "PineExitSync ticket=%s pine_exit=%s pine_reason=%s wait=%.1f "
                "bid=%s ask=%s broker_sl=%s broker_tp=%s",
                ticket,
                trade.get("exit"),
                trade.get("exit_reason"),
                pine_ago,
                bid,
                ask,
                getattr(pos, "sl", None),
                getattr(pos, "tp", None),
            )
            bot_events.emit(
                "INFO",
                "pine_exit_sync",
                f"closing ticket={ticket} wait={pine_ago:.1f}s",
                trade_id=str(trade["id"]),
                ticket=ticket,
                data={
                    "pine_exit": trade.get("exit"),
                    "pine_reason": trade.get("exit_reason"),
                    "wait_sec": round(pine_ago, 1),
                },
            )
            if dry_run:
                log.info("DRY_RUN would PINE_EXIT_SYNC close ticket=%s", ticket)
                floating = round(float(pos.profit + pos.swap), 2)
                update_trade(db, trade["id"], {"mt5_profit": floating})
                if timing is not None:
                    timing.exit_sync_ms += (time.monotonic() - t_ex) * 1000.0
                return

            result = mt5.safe_close_position(ticket)
            if timing is not None:
                timing.exit_sync_ms += (time.monotonic() - t_ex) * 1000.0
            if _is_no_network(result) and link_watch is not None:
                link_watch.note_down()
            if (result.error or "") == "frozen_retry":
                # 10029: leave position; broker may close via SL — retry next poll.
                floating = round(float(pos.profit + pos.swap), 2)
                update_trade(db, trade["id"], {"mt5_profit": floating})
                bot_events.emit(
                    "WARNING",
                    "pine_exit_sync",
                    "frozen_retry 10029",
                    trade_id=str(trade["id"]),
                    ticket=ticket,
                )
                return
            if not result.ok:
                # 10031: retry next poll without sticky mt5_error (same idea as 10029).
                if _is_no_network(result):
                    floating = round(float(pos.profit + pos.swap), 2)
                    update_trade(db, trade["id"], {"mt5_profit": floating})
                    log.warning(
                        "PINE_EXIT_SYNC network down ticket=%s — retry next poll",
                        ticket,
                    )
                    return
                log.error(
                    "PINE_EXIT_SYNC close failed ticket=%s retcode=%s comment=%r error=%s",
                    ticket,
                    result.retcode,
                    result.comment,
                    result.error,
                )
                bot_events.emit(
                    "ERROR",
                    "error",
                    f"PINE_EXIT_SYNC failed retcode={result.retcode}",
                    trade_id=str(trade["id"]),
                    ticket=ticket,
                    data={"retcode": result.retcode, "error": result.error},
                )
                try:
                    update_trade(
                        db,
                        trade["id"],
                        {
                            "mt5_error": (
                                f"PINE_EXIT_SYNC close failed retcode={result.retcode} "
                                f"{result.error or result.comment or ''}"
                            )[:500]
                        },
                    )
                except Exception:
                    pass
                return

            # already_closed (missing / 10036) or successful send → history sync below.
            pos = mt5.get_position(ticket)
            if pos is not None and (result.error or "") != "already_closed":
                log.error("PINE_EXIT_SYNC ticket=%s still open after close_position", ticket)
                return
            # Fall through to OUT-deal sync below.
        else:
            floating = round(float(pos.profit + pos.swap), 2)
            prev_profit = to_float(trade.get("mt5_profit"))
            profit_changed = prev_profit is None or abs(prev_profit - floating) >= 0.01

            if not profit_changed:
                log.debug(
                    "Open ticket=%s unchanged floating=%s bot_lock=%s",
                    ticket,
                    floating,
                    trade.get("bot_lock_state") or "none",
                )
                return

            update_trade(db, trade["id"], {"mt5_profit": floating})
            log.info(
                "Open ticket=%s floating=%s bot_lock=%s",
                ticket,
                floating,
                trade.get("bot_lock_state") or "none",
            )
            return

    # No open position — only mark closed if we have an OUT deal for THIS position.
    deals = history_deals_for(mt5, ticket, trade.get("copied_at"))
    if any(int(d.position_id) != ticket for d in deals):
        log.error(
            "Ticket %s: refusing close — deal position_id mismatch in history",
            ticket,
        )
        return
    out_deals = [d for d in deals if d.entry in (DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT)]
    if not out_deals:
        log.warning(
            "Ticket %s: no position and no exit deal for this position_id — not marking closed",
            ticket,
        )
        return

    last = max(out_deals, key=lambda d: d.time)
    if int(last.position_id) != ticket:
        log.error("Ticket %s: exit deal position_id=%s — refusing close", ticket, last.position_id)
        return
    profit = round(
        sum(d.profit + d.swap + getattr(d, "commission", 0.0) for d in deals),
        2,
    )
    exit_price = float(last.price)
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
    exit_dt = mt5.deal_time_to_utc(int(last.time), symbol)
    mt5_reason = deal_exit_reason(int(last.reason))
    exit_reason = resolve_exit_reason(trade, exit_price=exit_price, mt5_reason=mt5_reason)
    payload = {
        "mt5_close_price": exit_price,
        "mt5_closed_at": iso(exit_dt),
        "mt5_profit": profit,
        "mt5_exit_reason": exit_reason,
    }
    update_trade(db, trade["id"], payload)

    log.info(
        "MT5 close ticket=%s mt5_exit_reason=%s exit=%s profit=%s closed_at=%s",
        ticket,
        exit_reason,
        exit_price,
        profit,
        payload["mt5_closed_at"],
    )
    bot_events.emit(
        "INFO",
        "close",
        f"ticket={ticket} reason={exit_reason} profit={profit}",
        trade_id=str(trade["id"]),
        ticket=ticket,
        data={
            "exit": exit_price,
            "profit": profit,
            "mt5_exit_reason": exit_reason,
            "closed_at": payload["mt5_closed_at"],
        },
    )
    _emit_feedgap_exit(
        trade,
        mt5_reason=mt5_reason,
        mt5_close=exit_price,
        exit_reason=exit_reason,
        ticket=ticket,
    )


def _emit_timing_if_needed(timing: CycleTiming, total_ms: float, *, timing_log: bool) -> None:
    if not timing_log:
        return
    if total_ms < 1000.0 and not timing.opened:
        return
    bot_events.emit(
        "INFO",
        "timing",
        f"cycle {total_ms:.0f}ms queries={timing.n_queries} opened={int(timing.opened)}",
        data=timing.data(total_ms),
    )


def run_entry_cycle(
    db: Client,
    mt5: MT5Client,
    *,
    timing: CycleTiming,
    link_watch: Mt5LinkWatch,
    last_step: list[str] | None = None,
) -> int:
    """Fetch new signals (one query) and open. Returns number of successful opens."""

    def step(name: str) -> None:
        if last_step is not None:
            last_step[0] = name

    step("fetch_new_signals")
    t0 = time.monotonic()
    try:
        new_signals = fetch_new_signals(db)
    except Exception:
        log.exception("fetch_new_signals failed — continuing cycle")
        new_signals = []
    timing.fetch_new_ms += (time.monotonic() - t0) * 1000.0

    if new_signals:
        log.info("New signals: %s", len(new_signals))
    else:
        log.debug("New signals: 0")

    opened = 0
    for trade in new_signals:
        step(f"open:{trade.get('id')}")
        try:
            if open_signal(
                db,
                mt5,
                trade,
                timing=timing,
                link_watch=link_watch,
            ):
                opened += 1
        except Exception:
            log.exception("Failed to open trade %s", trade.get("id"))
            bot_events.emit(
                "ERROR",
                "error",
                "exception while opening",
                trade_id=str(trade.get("id")) if trade.get("id") else None,
            )
            try:
                update_trade(db, trade["id"], {"mt5_error": "exception while opening, see bot log"})
            except Exception:
                log.exception("Could not write mt5_error for %s", trade.get("id"))
    return opened


# ts of the last range_live row written (one upsert per minute at most).
_range_last_ts: str | None = None


def run_range_live_step(db: Client, mt5: MT5Client) -> None:
    """Refresh the range cache; with RANGE_LIVE=1 upsert one `range_live` row per minute."""
    global _range_last_ts
    if not _range_active():
        return
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
    now = utcnow()
    if range_live.needs_daily_refresh(now):
        range_live.refresh_daily(mt5, symbol, now)
    range_live.refresh_intraday(mt5, symbol, now)
    if not env_bool("RANGE_LIVE", True):
        return
    row = range_live.snapshot(mt5, symbol, now)
    if row is None or row["ts"] == _range_last_ts:
        return
    _sb_call(
        "range_live_upsert",
        lambda: db.table(RANGE_TABLE).upsert(row, on_conflict="ts").execute(),
    )
    _range_last_ts = row["ts"]


def run_housekeep_cycle(
    db: Client,
    mt5: MT5Client,
    *,
    last_step: list[str] | None = None,
) -> None:
    """Gann / daily statics / orphan scan — independent of open positions."""

    def step(name: str) -> None:
        if last_step is not None:
            last_step[0] = name

    step("atr15")
    try:
        if atr15.needs_refresh():
            atr15.refresh(mt5, os.getenv("MT5_SYMBOL", "XAUUSD"))
    except Exception:
        log.exception("atr15 housekeep refresh failed")

    step("range_live")
    try:
        run_range_live_step(db, mt5)
    except Exception:
        log.exception("range_live housekeep failed")

    step("m5_bars")
    try:
        symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
        m5_bars.step(
            lambda name, rows: _sb_call(
                name,
                lambda: db.table("m5_bars").upsert(rows, on_conflict="bar_utc").execute(),
            ),
            mt5,
            symbol,
            utcnow(),
        )
    except Exception:
        log.exception("m5_bars housekeep failed")

    step("gann")
    try:
        sync_gann_levels(db, mt5)
    except Exception:
        log.exception("Gann level sync failed")

    step("statics")
    try:
        sync_daily_statics(db)
    except Exception:
        log.exception("Daily statics sync failed")

    step("orphans")
    try:
        check_orphans(db, mt5)
    except Exception:
        log.exception("Orphan position check failed")
    step("housekeep_done")


def run_manage_cycle(
    db: Client,
    mt5: MT5Client,
    *,
    timing: CycleTiming,
    link_watch: Mt5LinkWatch,
    entry_due: Any,
    run_entry_now: Any,
    last_step: list[str] | None = None,
) -> int:
    """Lock / pine_exit_sync / sync open tickets. Yields to entry when due.

    Returns current open-copied count after the pass.
    """

    def step(name: str) -> None:
        if last_step is not None:
            last_step[0] = name

    step("fetch_open_copied")
    try:
        open_copied = fetch_open_copied(db)
    except Exception:
        log.exception("fetch_open_copied failed — continuing cycle")
        open_copied = []
    log.debug("Open copied trades: %s", len(open_copied))
    dry_run = env_bool("DRY_RUN", False)

    for trade in open_copied:
        # Prefer entry checks if a poll tick is due (manage must not starve opens).
        if entry_due() and run_entry_now is not None:
            run_entry_now()

        tid = trade.get("id")
        step(f"lock:{tid}")
        try:
            t_lock = time.monotonic()
            trade = manage_lock(
                trade,
                mt5,
                update_trade=lambda tid_, payload, _db=db: update_trade(_db, tid_, payload),
                dry_run=dry_run,
            )
            timing.lock_ms += (time.monotonic() - t_lock) * 1000.0
            step(f"sync:{tid}")
            sync_trade(
                db,
                mt5,
                trade,
                timing=timing,
                link_watch=link_watch,
            )
        except Exception:
            log.exception("Failed to sync/lock trade %s", tid)
            bot_events.emit(
                "ERROR",
                "error",
                "exception while sync/lock",
                trade_id=str(tid) if tid else None,
                ticket=int(trade["mt5_ticket"]) if trade.get("mt5_ticket") else None,
            )

    step("done")
    return len(open_copied)


def run_cycle(db: Client, mt5: MT5Client, *, last_step: list[str] | None = None) -> None:
    """Backward-compatible full cycle (tests / manual). Prefer split loops in main()."""
    timing = CycleTiming()
    link = Mt5LinkWatch()
    global _active_timing
    _active_timing = timing
    try:
        if last_step is not None:
            last_step[0] = "ensure_connected"
        if not mt5.ensure_connected():
            log.error("Skipping cycle: MT5 is not connected")
            return
        run_entry_cycle(db, mt5, timing=timing, link_watch=link, last_step=last_step)
        run_manage_cycle(
            db,
            mt5,
            timing=timing,
            link_watch=link,
            entry_due=lambda: False,
            run_entry_now=None,
            last_step=last_step,
        )
        run_housekeep_cycle(db, mt5, last_step=last_step)
    finally:
        _active_timing = None


def main() -> None:
    global _active_timing  # query-count / timing context for _sb_call
    load_dotenv()
    bot_dir = Path(__file__).resolve().parent
    setup_logging(bot_dir)
    commit = git_commit_short(bot_dir)
    log.info(bot_start_banner(commit))

    poll_sec = env_float("POLL_SEC", 1)
    manage_sec = env_float("MANAGE_SEC", 1)
    housekeep_sec = env_float("HOUSEKEEP_SEC", 60)
    dry_run = env_bool("DRY_RUN", False)
    slow_cycle_sec = env_float("SLOW_CYCLE_SEC", 15.0)
    timing_log = env_bool("TIMING_LOG", True)

    db = connect_supabase()
    bot_events.start(db)
    try:
        bot_events.purge_older_than(30)
    except Exception:
        log.debug("bot_events purge skipped", exc_info=True)

    session = SessionManager(magic=MAGIC)
    try:
        mt5 = session.open()
    except MT5Error as exc:
        raise SystemExit(str(exc)) from exc

    account = mt5.account()
    log.info("MT5 connected: login=%s server=%s", account.login, account.server)
    symbol = os.getenv("MT5_SYMBOL", "XAUUSD")
    try:
        info = mt5.symbol_info(symbol)
        stops_pts = int(getattr(info, "trade_stops_level", 0) or 0)
        stops_usd = float(mt5.min_stop_distance(symbol))
        log.info(
            "Symbol %s stops_level=%s points = $%.2f (lock floor uses ×1.2)",
            symbol,
            stops_pts,
            stops_usd,
        )
    except Exception:
        log.exception("Could not read stops_level for %s", symbol)
    log.info("wick table=%s magic=%s filters=[]", TABLE, MAGIC)

    mintp_mode = _filter_mode("MINTP_MODE", "off")
    mintp_usd = env_float("MINTP_USD", 5.0)
    far_mode = _filter_mode("FAR_MODE", "off")
    far_max = env_float("FAR_MAX_USD", 5.0)
    far_colors_raw = (os.getenv("FAR_COLORS") or "london,ny").strip()
    atr15_mode = _filter_mode("ATR15_MODE", "off")
    atr15_lo = env_float("ATR15_LO", 13.0)
    atr15_hi = env_float("ATR15_HI", 18.7)

    try:
        atr15.refresh(mt5, symbol)
    except Exception:
        log.exception("atr15 startup refresh failed")

    range_write = env_bool("RANGE_LIVE", True)
    rangev_mode = _filter_mode("RANGEV_MODE", "shadow")
    rangev_lo = env_float("RANGEV_LO", 0.75)
    rangev_hi = env_float("RANGEV_HI", 1.25)
    if _range_active():
        try:
            range_live.refresh_daily(mt5, symbol)
            range_live.refresh_intraday(mt5, symbol, utcnow())
        except Exception:
            log.exception("range_live startup refresh failed")

    log.info(
        "Bot started. poll=%ss manage=%ss housekeep=%ss dry_run=%s lot=%s "
        "symbol=%s timing_log=%s mintp_mode=%s mintp_usd=%s far_mode=%s "
        "far_max=%s far_colors=%s atr15_mode=%s atr15_lo=%s atr15_hi=%s "
        "range_live=%s rangev_mode=%s rangev_lo=%s rangev_hi=%s",
        poll_sec,
        manage_sec,
        housekeep_sec,
        dry_run,
        env_float("LOT_SIZE", 0.01),
        symbol,
        timing_log,
        mintp_mode,
        mintp_usd,
        far_mode,
        far_max,
        far_colors_raw,
        atr15_mode,
        atr15_lo,
        atr15_hi,
        int(range_write),
        rangev_mode,
        rangev_lo,
        rangev_hi,
    )

    # Resume: open copied trades continue lock/sync after restart.
    try:
        open_count = len(fetch_open_copied(db))
    except Exception:
        open_count = 0
        log.exception("Resume open trades count failed")
    log.info("Resume open trades: %s", open_count)
    bot_events.emit(
        "INFO",
        "start",
        f"commit={commit} resume_open={open_count}",
        data={
            "commit": commit,
            "poll_sec": poll_sec,
            "manage_sec": manage_sec,
            "housekeep_sec": housekeep_sec,
            "resume_open": open_count,
            "mintp_mode": mintp_mode,
            "mintp_usd": mintp_usd,
            "far_mode": far_mode,
            "far_max": far_max,
            "far_colors": far_colors_raw,
            "atr15_mode": atr15_mode,
            "atr15_lo": atr15_lo,
            "atr15_hi": atr15_hi,
            "range_live": int(range_write),
            "rangev_mode": rangev_mode,
            "rangev_lo": rangev_lo,
            "rangev_hi": rangev_hi,
        },
    )

    link_watch = Mt5LinkWatch()
    next_entry = time.monotonic()
    next_manage = time.monotonic()
    next_housekeep = time.monotonic()

    try:
        while True:
            now = time.monotonic()
            try:
                mt5 = session.ensure()
            except MT5Error as exc:
                log.error("MT5 session lost: %s", exc)
                link_watch.note_down()
                bot_events.emit("ERROR", "error", f"MT5 session lost: {exc}")
                time.sleep(poll_sec)
                continue

            # Broker socket health (separate from Python API attach).
            try:
                if mt5.terminal_connected():
                    link_watch.note_up()
                else:
                    link_watch.note_down()
            except Exception:
                link_watch.note_down()

            did_work = False
            last_step = ["start"]

            def entry_due() -> bool:
                return time.monotonic() >= next_entry

            def do_entry() -> None:
                nonlocal next_entry, open_count, did_work
                global _active_timing
                timing = CycleTiming()
                _active_timing = timing
                t0 = time.monotonic()
                try:
                    if not mt5.ensure_connected():
                        log.error("Skipping entry cycle: MT5 is not connected")
                        link_watch.note_down()
                        return
                    opened = run_entry_cycle(
                        db,
                        mt5,
                        timing=timing,
                        link_watch=link_watch,
                        last_step=last_step,
                    )
                    if opened:
                        open_count += opened
                    did_work = True
                except Exception:
                    log.exception("entry cycle crashed at step=%s", last_step[0])
                    bot_events.emit(
                        "ERROR",
                        "error",
                        f"entry cycle crashed step={last_step[0]}",
                        data={"step": last_step[0]},
                    )
                finally:
                    total_ms = (time.monotonic() - t0) * 1000.0
                    _emit_timing_if_needed(timing, total_ms, timing_log=timing_log)
                    if total_ms / 1000.0 > slow_cycle_sec:
                        log.warning("Slow entry cycle %.1fs step=%s", total_ms / 1000.0, last_step[0])
                        bot_events.emit(
                            "WARNING",
                            "slow_cycle",
                            f"Slow entry cycle {total_ms/1000.0:.1f}s step={last_step[0]}",
                            data={"sec": round(total_ms / 1000.0, 2), "step": last_step[0]},
                        )
                    _active_timing = None
                    next_entry = time.monotonic() + poll_sec

            if entry_due():
                do_entry()

            if open_count > 0 and time.monotonic() >= next_manage:
                timing = CycleTiming()
                _active_timing = timing
                t0 = time.monotonic()
                try:
                    if not mt5.ensure_connected():
                        log.error("Skipping manage cycle: MT5 is not connected")
                        link_watch.note_down()
                    else:
                        open_count = run_manage_cycle(
                            db,
                            mt5,
                            timing=timing,
                            link_watch=link_watch,
                            entry_due=entry_due,
                            run_entry_now=do_entry,
                            last_step=last_step,
                        )
                        did_work = True
                except Exception:
                    log.exception("manage cycle crashed at step=%s", last_step[0])
                    bot_events.emit(
                        "ERROR",
                        "error",
                        f"manage cycle crashed step={last_step[0]}",
                        data={"step": last_step[0]},
                    )
                finally:
                    total_ms = (time.monotonic() - t0) * 1000.0
                    _emit_timing_if_needed(timing, total_ms, timing_log=timing_log)
                    if total_ms / 1000.0 > slow_cycle_sec:
                        log.warning(
                            "Slow manage cycle %.1fs step=%s",
                            total_ms / 1000.0,
                            last_step[0],
                        )
                        bot_events.emit(
                            "WARNING",
                            "slow_cycle",
                            f"Slow manage cycle {total_ms/1000.0:.1f}s step={last_step[0]}",
                            data={"sec": round(total_ms / 1000.0, 2), "step": last_step[0]},
                        )
                    _active_timing = None
                    next_manage = time.monotonic() + manage_sec

            if time.monotonic() >= next_housekeep:
                try:
                    if mt5.ensure_connected():
                        run_housekeep_cycle(db, mt5, last_step=last_step)
                except Exception:
                    log.exception("housekeep cycle crashed")
                finally:
                    next_housekeep = time.monotonic() + housekeep_sec

            # Heartbeat every loop so watchdog stays calm at POLL_SEC=1.
            (bot_dir / "heartbeat.txt").write_text(iso(utcnow()), encoding="utf-8")

            # Sleep until the nearer of entry/manage/housekeep due times.
            now = time.monotonic()
            wake = min(next_entry, next_housekeep)
            if open_count > 0:
                wake = min(wake, next_manage)
            delay = max(0.05, wake - now)
            time.sleep(min(delay, poll_sec))
    except KeyboardInterrupt:
        log.info("Stopped by user")
    finally:
        bot_events.stop()
        session.close()


if __name__ == "__main__":
    main()
