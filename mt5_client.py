"""Local MetaTrader 5 adapter.

Connects using `.env` credentials when present, otherwise attaches to an
already-open logged-in terminal. Exposes market open, SL/TP, trailing, close.
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal, TypeVar

_T = TypeVar("_T")

try:
    import MetaTrader5 as mt5
except ImportError:  # pragma: no cover - only missing before pip install
    mt5 = None

Side = Literal["buy", "sell"]

log = logging.getLogger("xaubot.mt5")
_OFFSET_FILE = Path(__file__).resolve().parent / "server_utc_offset.txt"
# Tickets currently being closed (lock + PINE_EXIT_SYNC same poll).
_closing_in_progress: set[int] = set()


def resolve_server_utc_offset(
    tick_time: int,
    utc_now: datetime,
    cached: timedelta | None,
    *,
    prev_tick_time: int | None = None,
    fresh_seconds: int = 120,
) -> tuple[timedelta, bool]:
    """Broker server clock minus UTC, as a whole number of hours.

    `tick_time` is server time stored as a unix-shaped integer (not UTC).
    Fresh only when `tick_time` **increased** since `prev_tick_time` **and** the
    tick matches `utc_now` under a whole-hour offset within `fresh_seconds`.
    An unchanged (or first-seen) tick is always stale — caller keeps `cached`.
    """
    utc_ts = utc_now.timestamp()
    best_err: float | None = None
    best_hours = 0
    for hours in range(-12, 15):
        err = abs((int(tick_time) - hours * 3600) - utc_ts)
        if best_err is None or err < best_err:
            best_err = err
            best_hours = hours
    matched = best_err is not None and best_err <= fresh_seconds
    increased = prev_tick_time is not None and int(tick_time) > int(prev_tick_time)
    if matched and increased:
        return timedelta(hours=best_hours), True
    if cached is not None:
        return cached, False
    return timedelta(0), False


def _load_server_offset() -> timedelta | None:
    try:
        raw = _OFFSET_FILE.read_text(encoding="utf-8").strip()
        return timedelta(hours=int(raw))
    except (OSError, ValueError):
        return None


def _save_server_offset(offset: timedelta) -> None:
    hours = int(round(offset.total_seconds() / 3600))
    try:
        _OFFSET_FILE.write_text(str(hours), encoding="utf-8")
    except OSError:
        log.warning("Could not save server UTC offset")


WM_COMMAND = 0x0111
MT_WMCMD_EXPERTS = 32851
VK_CONTROL = 0x11
VK_E = 0x45
KEYEVENTF_KEYUP = 0x0002


def _mt5_slow_warn_sec() -> float:
    """Wall-clock threshold for slow MT5 call WARNING (same thread — no cancel)."""
    raw = os.getenv("MT5_SLOW_WARN_SEC") or os.getenv("MT5_CALL_TIMEOUT_SEC", "15")
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 15.0


def call_timed(name: str, fn: Callable[[], _T]) -> _T:
    """Run an MT5 call on the current thread; WARNING if slower than MT5_SLOW_WARN_SEC.

    MetaTrader5 is not thread-safe — never wrap native calls in worker threads.
    There is no hard cancel; only duration logging. Real HTTP timeouts belong to Supabase.
    """
    t0 = time.monotonic()
    try:
        return fn()
    finally:
        elapsed = time.monotonic() - t0
        limit = _mt5_slow_warn_sec()
        if elapsed > limit:
            log.warning("MT5 slow op=%s %.1fs (warn>%.0fs)", name, elapsed, limit)


class MT5Error(RuntimeError):
    """Raised when a MetaTrader 5 call fails."""


@dataclass(frozen=True)
class TradeResult:
    ok: bool
    ticket: int | None = None
    deal: int | None = None
    price: float | None = None
    volume: float | None = None
    sl: float | None = None
    tp: float | None = None
    retcode: int | None = None
    comment: str = ""
    error: str = ""

    def raise_if_failed(self) -> TradeResult:
        if not self.ok:
            raise MT5Error(self.error or self.comment or "MT5 trade failed")
        return self


def _require_mt5():
    if mt5 is None:
        raise MT5Error("MetaTrader5 is not installed. Run: pip install -r requirements.txt")
    return mt5


def _env_optional(name: str) -> str | None:
    value = os.getenv(name, "")
    value = str(value).strip().strip('"').strip("'")
    return value or None


def default_terminal_path() -> str | None:
    candidates = [
        os.getenv("MT5_PATH") or "",
        r"C:\Program Files\MetaTrader 5\terminal64.exe",
        r"C:\Program Files\GBE MetaTrader 5 Terminal\terminal64.exe",
        r"C:\Program Files (x86)\MetaTrader 5\terminal64.exe",
    ]
    for raw in candidates:
        path = raw.strip().strip('"').strip("'")
        if path and Path(path).is_file():
            return str(Path(path))
    return None


class MT5Client:
    def __init__(
        self,
        *,
        path: str | None = None,
        login: int | None = None,
        password: str | None = None,
        server: str | None = None,
        magic: int = 0,
        deviation: int = 30,
    ) -> None:
        self.path = path
        self.login = login
        self.password = password
        self.server = server
        self.magic = magic
        self.deviation = deviation
        self._server_utc_offset = _load_server_offset()
        # Per-symbol: last tick.time seen, and pending offset awaiting 3 fresh confirms.
        self._last_tick_time: dict[str, int] = {}
        self._offset_pending: dict[str, tuple[timedelta, int]] = {}

    @classmethod
    def from_env(cls, *, magic: int = 0, deviation: int = 30) -> MT5Client:
        login_raw = _env_optional("MT5_LOGIN")
        login = None
        if login_raw:
            try:
                login = int(login_raw)
            except ValueError as exc:
                raise MT5Error("MT5_LOGIN must be a number") from exc
        return cls(
            path=_env_optional("MT5_PATH") or default_terminal_path(),
            login=login,
            password=_env_optional("MT5_PASSWORD"),
            server=_env_optional("MT5_SERVER"),
            magic=magic,
            deviation=deviation,
        )

    def connect(self) -> None:
        api = _require_mt5()
        timeout = int(os.getenv("MT5_TIMEOUT_MS", "90000"))
        path = self.path or default_terminal_path()

        # Prefer attaching to the already-open terminal session.
        if self._attach(api, path, timeout):
            if self._account_matches(api) or (self.login is None and api.account_info() is not None):
                self.ensure_algo_trading()
                return
            if self._can_login() and api.login(
                self.login,
                password=self.password,
                server=self.server,
                timeout=timeout,
            ):
                if self._account_matches(api):
                    self.ensure_algo_trading()
                    return
            if api.account_info() is not None and self.login is None:
                self.ensure_algo_trading()
                return
            api.shutdown()

        if self._can_login():
            kwargs: dict[str, Any] = {
                "login": self.login,
                "password": self.password,
                "server": self.server,
                "timeout": timeout,
            }
            if path:
                ok = api.initialize(Path(path).as_posix(), **kwargs)
            else:
                ok = api.initialize(**kwargs)
            if ok and self._account_matches(api):
                self.ensure_algo_trading()
                return
            err = api.last_error()
            api.shutdown()
            raise MT5Error(self._connect_error(err, path))

        err = api.last_error()
        raise MT5Error(self._connect_error(err, path))

    def trade_allowed(self) -> bool:
        api = _require_mt5()
        info = api.terminal_info()
        return bool(info and info.trade_allowed)

    def terminal_connected(self) -> bool:
        """True when the terminal reports a live broker link (not just a local API attach)."""
        api = _require_mt5()
        info = api.terminal_info()
        if info is None:
            return False
        # `connected` is the broker socket; fall back to trade_allowed if missing.
        if hasattr(info, "connected"):
            return bool(info.connected)
        return bool(getattr(info, "trade_allowed", False))

    def ensure_algo_trading(self, *, retries: int = 3) -> bool:
        """Turn on the MT5 Algo Trading toolbar button if it is off."""
        api = _require_mt5()
        if self.trade_allowed():
            return True

        hwnd = self._find_terminal_hwnd()
        if hwnd is None:
            return self.trade_allowed()

        user32 = ctypes.windll.user32
        for _ in range(max(1, retries)):
            if self.trade_allowed():
                return True
            # Ctrl+E is the reliable toggle on current MT5 builds.
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.2)
            user32.keybd_event(VK_CONTROL, 0, 0, 0)
            user32.keybd_event(VK_E, 0, 0, 0)
            user32.keybd_event(VK_E, 0, KEYEVENTF_KEYUP, 0)
            user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
            time.sleep(0.8)
            if self.trade_allowed():
                return True
            # Fallback: toolbar command id used by many MT5 builds.
            user32.PostMessageW(hwnd, WM_COMMAND, MT_WMCMD_EXPERTS, 0)
            time.sleep(0.8)

        return self.trade_allowed()

    def _find_terminal_hwnd(self) -> int | None:
        user32 = ctypes.windll.user32
        found: list[int] = []
        login_text = str(self.login) if self.login is not None else ""
        try:
            account = self.account()
            login_text = str(account.login)
        except Exception:
            pass

        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def each(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ""
            low = title.lower()
            if "metatrader" in low or "vantage" in low or (login_text and login_text in title):
                found.append(int(hwnd))
            return True

        user32.EnumWindows(EnumWindowsProc(each), 0)
        return found[0] if found else None

    def _can_login(self) -> bool:
        return self.login is not None and bool(self.password) and bool(self.server)

    def _account_matches(self, api) -> bool:
        account = api.account_info()
        if account is None:
            return False
        if self.login is None:
            return True
        if int(account.login) != int(self.login):
            return False
        if self.server and account.server != self.server:
            return False
        return True

    @staticmethod
    def _attach(api, path: str | None, timeout: int) -> bool:
        if path:
            posix = Path(path).as_posix()
            if api.initialize(posix, timeout=timeout):
                return True
        return bool(api.initialize(timeout=timeout))

    @staticmethod
    def _connect_error(err: Any, path: str | None) -> str:
        code = err[0] if err else None
        if code == -10005:
            return (
                f"MT5 initialize failed: {err}. "
                "Open MetaTrader 5, log in to the account once in the GUI, "
                "enable Python (Tools → Options → Community), then retry."
            )
        if code == -6:
            return (
                f"MT5 authorization failed: {err}. "
                "Check MT5_LOGIN / MT5_PASSWORD / MT5_SERVER, and keep only one MT5 terminal open."
            )
        where = f" path={path}" if path else ""
        return f"MT5 connect failed: {err}.{where}"

    def disconnect(self) -> None:
        if mt5 is not None:
            mt5.shutdown()

    def is_connected(self) -> bool:
        if mt5 is None:
            return False
        return mt5.account_info() is not None

    def ensure_connected(self) -> bool:
        if self.is_connected():
            self.ensure_algo_trading()
            return True
        try:
            self.connect()
            return True
        except MT5Error:
            return False

    def account(self):
        api = _require_mt5()
        info = api.account_info()
        if info is None:
            raise MT5Error(f"No account info: {api.last_error()}")
        return info

    def symbol_info(self, symbol: str):
        api = _require_mt5()
        info = api.symbol_info(symbol)
        if info is None or not info.visible:
            if not api.symbol_select(symbol, True):
                raise MT5Error(f"Cannot select symbol {symbol}: {api.last_error()}")
            info = api.symbol_info(symbol)
        if info is None:
            raise MT5Error(f"No symbol info for {symbol}: {api.last_error()}")
        return info

    def tick(self, symbol: str):
        api = _require_mt5()
        self.symbol_info(symbol)
        tick = api.symbol_info_tick(symbol)
        if tick is None:
            raise MT5Error(f"No tick for {symbol}: {api.last_error()}")
        return tick

    def server_utc_offset(self, symbol: str) -> timedelta:
        """Server clock minus UTC. Fresh ticks may update the cache; stale ticks reuse it.

        Empty cache: first fresh match is accepted immediately.
        Replacing an existing cache needs 3 consecutive fresh observations of the
        same new value. Unaccepted values are never written to disk.
        """
        tick = self.tick(symbol)
        tick_time = int(tick.time)
        prev = self._last_tick_time.get(symbol)
        offset, fresh = resolve_server_utc_offset(
            tick_time,
            datetime.now(timezone.utc),
            self._server_utc_offset,
            prev_tick_time=prev,
        )
        self._last_tick_time[symbol] = tick_time

        if not fresh:
            if prev is not None and tick_time == prev:
                log.debug(
                    "Server UTC offset change rejected (stale tick) symbol=%s tick_time=%s",
                    symbol,
                    tick_time,
                )
            if self._server_utc_offset is not None:
                return self._server_utc_offset
            log.warning(
                "Stale tick for %s and no cached offset — deal times left as UTC", symbol
            )
            return timedelta(0)

        # Fresh match: same as cache → keep / reaffirm; clear any pending change.
        if self._server_utc_offset is not None and offset == self._server_utc_offset:
            self._offset_pending.pop(symbol, None)
            _save_server_offset(offset)
            return offset

        # No cache yet → accept the first fresh match immediately.
        if self._server_utc_offset is None:
            self._offset_pending.pop(symbol, None)
            hours = int(offset.total_seconds() // 3600)
            log.info("Server UTC offset %s hours", hours)
            self._server_utc_offset = offset
            _save_server_offset(offset)
            return offset

        # Replacing an existing cache — need 3 consecutive confirms.
        pending = self._offset_pending.get(symbol)
        if pending is not None and pending[0] == offset:
            count = pending[1] + 1
        else:
            count = 1
        if count < 3:
            self._offset_pending[symbol] = (offset, count)
            log.debug(
                "Server UTC offset change rejected (pending %s/3) symbol=%s hours=%s",
                count,
                symbol,
                int(offset.total_seconds() // 3600),
            )
            return self._server_utc_offset

        self._offset_pending.pop(symbol, None)
        hours = int(offset.total_seconds() // 3600)
        log.info("Server UTC offset %s hours", hours)
        self._server_utc_offset = offset
        _save_server_offset(offset)
        return offset

    def deal_time_to_utc(self, deal_time: int, symbol: str) -> datetime:
        """Convert an MT5 deal.time (server clock) to UTC."""
        as_utc = datetime.fromtimestamp(int(deal_time), tz=timezone.utc)
        return as_utc - self.server_utc_offset(symbol)

    def normalize_price(self, price: float, symbol: str | Any) -> float:
        """Snap to symbol digits / point grid (avoids 4377.422 on digits=2)."""
        info = symbol if hasattr(symbol, "digits") else self.symbol_info(symbol)
        digits = int(getattr(info, "digits", 2) or 2)
        point = float(getattr(info, "point", 0) or 0) or (10 ** (-digits))
        snapped = round(float(price) / point) * point
        return round(snapped, digits)

    def normalize_volume(self, lots: float, symbol: str | Any) -> float:
        info = symbol if hasattr(symbol, "volume_step") else self.symbol_info(symbol)
        step = info.volume_step or 0.01
        lots = max(info.volume_min, min(info.volume_max, lots))
        steps = round(lots / step)
        return round(steps * step, 8)

    def min_stop_distance(self, symbol: str | Any) -> float:
        info = symbol if hasattr(symbol, "trade_stops_level") else self.symbol_info(symbol)
        return (info.trade_stops_level or 0) * info.point

    def filling_modes(self, symbol: str | Any) -> list[int]:
        api = _require_mt5()
        info = symbol if hasattr(symbol, "filling_mode") else self.symbol_info(symbol)
        modes: list[int] = []
        filling = info.filling_mode
        if filling & 1:
            modes.append(api.ORDER_FILLING_FOK)
        if filling & 2:
            modes.append(api.ORDER_FILLING_IOC)
        modes.append(api.ORDER_FILLING_RETURN)
        seen: set[int] = set()
        unique: list[int] = []
        for mode in modes:
            if mode not in seen:
                seen.add(mode)
                unique.append(mode)
        return unique

    def open_market(
        self,
        symbol: str,
        side: Side,
        volume: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        comment: str = "",
        magic: int | None = None,
        deviation: int | None = None,
    ) -> TradeResult:
        api = _require_mt5()
        if side not in ("buy", "sell"):
            return TradeResult(ok=False, error=f"invalid side: {side}")

        info = self.symbol_info(symbol)
        tick = self.tick(symbol)
        order_type = api.ORDER_TYPE_BUY if side == "buy" else api.ORDER_TYPE_SELL
        price = tick.ask if side == "buy" else tick.bid
        lots = self.normalize_volume(volume, info)
        sl_price = self.normalize_price(sl, info) if sl is not None else 0.0
        tp_price = self.normalize_price(tp, info) if tp is not None else 0.0

        request = {
            "action": api.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lots,
            "type": order_type,
            "price": self.normalize_price(price, info),
            "sl": sl_price,
            "tp": tp_price,
            "deviation": deviation if deviation is not None else self.deviation,
            "magic": self.magic if magic is None else magic,
            "comment": comment[:31],
            "type_time": api.ORDER_TIME_GTC,
        }
        return self._send_deal(request, info)

    def set_sl_tp(
        self,
        ticket: int,
        *,
        sl: float | None = None,
        tp: float | None = None,
    ) -> TradeResult:
        """Set stop and/or take profit. Omitted values keep the current level."""
        api = _require_mt5()
        pos = self.get_position(ticket)
        if pos is None:
            return TradeResult(ok=False, ticket=ticket, error=f"position {ticket} not found")

        info = self.symbol_info(pos.symbol)
        new_sl = pos.sl if sl is None else self.normalize_price(sl, info)
        new_tp = pos.tp if tp is None else self.normalize_price(tp, info)
        if new_sl == pos.sl and new_tp == pos.tp:
            return TradeResult(
                ok=True,
                ticket=ticket,
                sl=new_sl,
                tp=new_tp,
                comment="unchanged",
            )

        request = {
            "action": api.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": pos.symbol,
            "sl": new_sl,
            "tp": new_tp,
            "magic": pos.magic,
        }
        result = call_timed("order_send_sltp", lambda: api.order_send(request))
        out = self._from_result(result, ticket=ticket, sl=new_sl, tp=new_tp)
        if not out.ok:
            # Keep exact sent levels visible for Invalid stops debugging.
            err = out.error or out.comment or "set_sl_tp failed"
            detail = (
                f"{err} | sent sl={new_sl!r} tp={new_tp!r} "
                f"retcode={out.retcode} comment={out.comment!r}"
            )
            return TradeResult(
                ok=False,
                ticket=ticket,
                sl=new_sl,
                tp=new_tp,
                retcode=out.retcode,
                comment=out.comment,
                error=detail,
            )
        return out

    def set_sl(self, ticket: int, sl: float) -> TradeResult:
        return self.set_sl_tp(ticket, sl=sl)

    def set_tp(self, ticket: int, tp: float) -> TradeResult:
        return self.set_sl_tp(ticket, tp=tp)

    def trail_stop(
        self,
        ticket: int,
        *,
        distance: float,
        activate: float = 0.0,
        step: float = 0.0,
    ) -> TradeResult:
        """Move SL only in the profit direction, keeping `distance` from price.

        `distance` / `activate` / `step` are in price units (gold: 2.0 = $2).
        Trailing starts after floating profit >= `activate`. SL moves only if
        the improvement is at least `step` (0 = every better tick).
        """
        pos = self.get_position(ticket)
        if pos is None:
            return TradeResult(ok=False, ticket=ticket, error=f"position {ticket} not found")

        info = self.symbol_info(pos.symbol)
        tick = self.tick(pos.symbol)
        is_buy = pos.type == 0
        price = tick.bid if is_buy else tick.ask
        entry = float(pos.price_open)
        profit_distance = (price - entry) if is_buy else (entry - price)

        if profit_distance < activate:
            return TradeResult(
                ok=True,
                ticket=ticket,
                sl=pos.sl,
                tp=pos.tp,
                comment="trail not activated",
            )

        candidate = price - distance if is_buy else price + distance
        min_dist = self.min_stop_distance(info)
        if min_dist:
            if is_buy:
                candidate = min(candidate, price - min_dist)
            else:
                candidate = max(candidate, price + min_dist)
        candidate = self.normalize_price(candidate, info)

        current_sl = float(pos.sl or 0.0)
        if current_sl:
            improved = (candidate - current_sl) if is_buy else (current_sl - candidate)
            if improved < (step or 0.0):
                return TradeResult(
                    ok=True,
                    ticket=ticket,
                    sl=current_sl,
                    tp=pos.tp,
                    comment="trail step not reached",
                )

        return self.set_sl(ticket, candidate)

    def close_position(self, ticket: int, volume: float | None = None) -> TradeResult:
        api = _require_mt5()
        pos = self.get_position(ticket)
        if pos is None:
            return TradeResult(ok=False, ticket=ticket, error=f"position {ticket} not found")

        info = self.symbol_info(pos.symbol)
        tick = self.tick(pos.symbol)
        lots = self.normalize_volume(volume if volume is not None else pos.volume, info)
        is_buy = pos.type == 0
        request = {
            "action": api.TRADE_ACTION_DEAL,
            "position": ticket,
            "symbol": pos.symbol,
            "volume": lots,
            "type": api.ORDER_TYPE_SELL if is_buy else api.ORDER_TYPE_BUY,
            "price": tick.bid if is_buy else tick.ask,
            "deviation": self.deviation,
            "magic": pos.magic,
            "comment": "close",
            "type_time": api.ORDER_TIME_GTC,
        }
        return self._send_deal(request, info, ticket=ticket)

    def safe_close_position(self, ticket: int, volume: float | None = None) -> TradeResult:
        """Close if the position still exists; treat missing/10036 as already closed (ok).

        Uses a per-ticket in-memory guard so lock + PINE_EXIT_SYNC in the same poll
        do not both send a close.

        retcode 10029 (trade disabled / frozen near SL): not a hard failure —
        returns error=\"frozen_retry\" so callers skip mt5_error and try next poll.
        """
        ticket_i = int(ticket)
        if ticket_i in _closing_in_progress:
            return TradeResult(
                ok=True,
                ticket=ticket_i,
                comment="closing_in_progress",
                error="already_closed",
            )
        if self.get_position(ticket_i) is None:
            return TradeResult(
                ok=True,
                ticket=ticket_i,
                comment="already_closed",
                error="already_closed",
            )
        _closing_in_progress.add(ticket_i)
        try:
            result = self.close_position(ticket_i, volume)
            if result.ok:
                return result
            err = f"{result.error or ''} {result.comment or ''}".lower()
            if result.retcode == 10036 or "not found" in err or "doesn't exist" in err:
                return TradeResult(
                    ok=True,
                    ticket=ticket_i,
                    retcode=result.retcode,
                    comment=result.comment or "already_closed",
                    error="already_closed",
                )
            # 10029 = trade disabled (broker freezes position near SL/TP).
            if result.retcode == 10029 or "trade is disabled" in err or "frozen" in err:
                log.warning(
                    "SafeClose frozen ticket=%s retcode=10029 — retry next poll",
                    ticket_i,
                )
                return TradeResult(
                    ok=False,
                    ticket=ticket_i,
                    retcode=result.retcode or 10029,
                    comment=result.comment or "frozen",
                    error="frozen_retry",
                )
            return result
        finally:
            _closing_in_progress.discard(ticket_i)

    def get_position(self, ticket: int):
        api = _require_mt5()
        positions = api.positions_get(ticket=ticket)
        if positions:
            return positions[0]
        return None

    def positions(self, symbol: str | None = None, magic: int | None = None) -> list:
        api = _require_mt5()
        raw = api.positions_get(symbol=symbol) if symbol else api.positions_get()
        if raw is None:
            return []
        rows = list(raw)
        if magic is not None:
            rows = [p for p in rows if p.magic == magic]
        return rows

    def copy_rates(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        date_to: datetime,
        *,
        as_server_clock: bool = False,
    ) -> list:
        """Fetch rates. Inputs are real UTC unless `as_server_clock=True`.

        Always pass timezone-aware UTC datetimes into `copy_rates_range` so the
        Python package does not reinterpret naive times as the VPS local zone.
        When `as_server_clock` is False (default), shift the window by
        `server_utc_offset` so the broker returns bars for the intended UTC range.
        """
        api = _require_mt5()
        self.symbol_info(symbol)
        start = date_from if date_from.tzinfo else date_from.replace(tzinfo=timezone.utc)
        end = date_to if date_to.tzinfo else date_to.replace(tzinfo=timezone.utc)
        start = start.astimezone(timezone.utc)
        end = end.astimezone(timezone.utc)
        if not as_server_clock:
            off = self.server_utc_offset(symbol)
            start = start + off
            end = end + off
        rates = api.copy_rates_range(symbol, timeframe, start, end)
        return list(rates) if rates is not None else []

    def m1_open_at(self, symbol: str, when: datetime) -> tuple[float, datetime] | None:
        """Open of the M1 bar at/after `when` (UTC-aware).

        MT5 bar times are broker-server clock; convert with server_utc_offset.
        """
        api = _require_mt5()
        off = self.server_utc_offset(symbol)
        when_utc = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        # Server wall clock expressed as aware UTC (avoids naive→local VPS reinterpret).
        start_srv = (when_utc.astimezone(timezone.utc) + off).astimezone(timezone.utc)
        end_srv = (when_utc.astimezone(timezone.utc) + off + timedelta(minutes=3)).astimezone(
            timezone.utc
        )
        rates = api.copy_rates_range(symbol, api.TIMEFRAME_M1, start_srv, end_srv)
        if rates is None or len(rates) == 0:
            return None
        bar = rates[0]
        open_price = float(bar["open"])
        bar_as_utc = datetime.fromtimestamp(int(bar["time"]), tz=timezone.utc)
        bar_utc = bar_as_utc - off
        return open_price, bar_utc

    def daily_prev_close(self, symbol: str) -> tuple[float, datetime] | None:
        """Close of the last completed daily bar (timestamp in real UTC)."""
        api = _require_mt5()
        self.symbol_info(symbol)
        bars = api.copy_rates_from_pos(symbol, api.TIMEFRAME_D1, 0, 2)
        if bars is None or len(bars) < 2:
            return None
        prev = bars[0]
        off = self.server_utc_offset(symbol)
        bar_as_utc = datetime.fromtimestamp(int(prev["time"]), tz=timezone.utc)
        return float(prev["close"]), bar_as_utc - off

    def m5_bars(self, symbol: str, count: int = 5) -> list:
        """Latest M5 bars; index 0 is oldest among the returned set, -1 is current forming."""
        api = _require_mt5()
        self.symbol_info(symbol)
        bars = api.copy_rates_from_pos(symbol, api.TIMEFRAME_M5, 0, count)
        return list(bars) if bars is not None else []

    def m1_bars_since(self, symbol: str, since: datetime, *, pad_minutes: int = 2) -> list[dict]:
        """M1 OHLC from `since` UTC through now+pad, with `time` as UTC unix.

        `copy_rates_range` expects broker-server wall times. We shift the request
        window by `server_utc_offset` and convert each bar time back to UTC so
        callers can compare against entry_time / copied_at in real UTC.
        """
        api = _require_mt5()
        self.symbol_info(symbol)
        off = self.server_utc_offset(symbol)
        since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        since_utc = since_utc.astimezone(timezone.utc)
        end_utc = datetime.now(timezone.utc) + timedelta(minutes=max(0, pad_minutes))
        # Server wall clock tagged as UTC — MT5 docs want tz-aware UTC, not naive local.
        start_srv = (since_utc + off).astimezone(timezone.utc)
        end_srv = (end_utc + off).astimezone(timezone.utc)
        rates = api.copy_rates_range(symbol, api.TIMEFRAME_M1, start_srv, end_srv)
        out: list[dict] = []
        seen_times: set[int] = set()

        def _append(bar: Any) -> None:
            bar_as_utc = datetime.fromtimestamp(int(bar["time"]), tz=timezone.utc)
            bar_utc = bar_as_utc - off
            if bar_utc < since_utc:
                return
            ts = int(bar_utc.timestamp())
            if ts in seen_times:
                # Prefer later copy (forming bar from from_pos may be fresher OHLC).
                for i, existing in enumerate(out):
                    if existing["time"] == ts:
                        out[i] = {
                            "time": ts,
                            "open": float(bar["open"]),
                            "high": float(bar["high"]),
                            "low": float(bar["low"]),
                            "close": float(bar["close"]),
                        }
                        return
                return
            seen_times.add(ts)
            out.append(
                {
                    "time": ts,
                    "open": float(bar["open"]),
                    "high": float(bar["high"]),
                    "low": float(bar["low"]),
                    "close": float(bar["close"]),
                }
            )

        if rates is not None:
            for bar in rates:
                _append(bar)

        # Explicitly include the forming (unclosed) M1 bar — range can omit it.
        forming = api.copy_rates_from_pos(symbol, api.TIMEFRAME_M1, 0, 1)
        if forming is not None and len(forming) > 0:
            _append(forming[0])

        out.sort(key=lambda b: b["time"])
        return out

    def history_deals_by_position(self, position_ticket: int, *, lookback_days: int = 30) -> list:
        """Deals for one MT5 position only (entry + exit). Never filter by order id.

        Always load a date range into the terminal history first — otherwise
        `history_deals_get(position=...)` can return empty and the bot would
        warn forever without marking closed.
        """
        api = _require_mt5()
        pid = int(position_ticket)
        end = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)
        start = end - timedelta(days=max(1, lookback_days))

        def _fetch() -> list:
            # Prime history window (Python API has no separate history_select).
            api.history_deals_get(start, end)
            deals = api.history_deals_get(position=pid)
            if deals:
                return [d for d in deals if int(d.position_id) == pid]
            # Fallback: range query + strict position_id filter.
            deals = api.history_deals_get(start, end)
            if not deals:
                return []
            return [d for d in deals if int(d.position_id) == pid]

        return call_timed("history_deals_by_position", _fetch)

    def history_deals(
        self,
        date_from: datetime,
        date_to: datetime,
        *,
        ticket: int | None = None,
    ) -> list:
        api = _require_mt5()
        deals = api.history_deals_get(date_from, date_to)
        if not deals:
            return []
        rows = list(deals)
        if ticket is None:
            return rows
        # Position id only — do not match d.order (different id space).
        pid = int(ticket)
        return [d for d in rows if int(d.position_id) == pid]

    def _send_deal(self, request: dict[str, Any], info, ticket: int | None = None) -> TradeResult:
        api = _require_mt5()
        result = None
        for mode in self.filling_modes(info):
            request["type_filling"] = mode

            def _send(req=dict(request)):
                return api.order_send(req)

            result = call_timed("order_send", _send)
            if result is None:
                continue
            if result.retcode == api.TRADE_RETCODE_DONE:
                break
            if result.retcode != api.TRADE_RETCODE_INVALID_FILL:
                break
        return self._from_result(result, ticket=ticket, sl=request.get("sl"), tp=request.get("tp"))

    def _from_result(
        self,
        result,
        *,
        ticket: int | None = None,
        sl: float | None = None,
        tp: float | None = None,
    ) -> TradeResult:
        api = _require_mt5()
        if result is None:
            return TradeResult(
                ok=False,
                ticket=ticket,
                sl=sl,
                tp=tp,
                error=f"order_send returned None: {api.last_error()}",
            )
        ok = result.retcode == api.TRADE_RETCODE_DONE
        filled_ticket = int(result.order or result.deal or 0) or ticket
        return TradeResult(
            ok=ok,
            ticket=filled_ticket,
            deal=int(result.deal) if getattr(result, "deal", 0) else None,
            price=float(result.price) if getattr(result, "price", 0) else None,
            volume=float(result.volume) if getattr(result, "volume", 0) else None,
            sl=sl,
            tp=tp,
            retcode=int(result.retcode),
            comment=str(result.comment or ""),
            error="" if ok else f"retcode={result.retcode} comment={result.comment}",
        )


if __name__ == "__main__":
    import getpass

    from dotenv import load_dotenv

    load_dotenv()
    api = _require_mt5()
    path = _env_optional("MT5_PATH") or default_terminal_path()
    timeout = int(os.getenv("MT5_TIMEOUT_MS", "90000"))
    default_login = _env_optional("MT5_LOGIN") or ""
    default_server = _env_optional("MT5_SERVER") or "GBEbrokers-Demo"

    print(f"Terminal path: {path}")
    print("Open GBE MetaTrader 5 first, then enter account details below.")
    print()

    login_raw = input(f"Login [{default_login}]: ").strip() or default_login
    password = getpass.getpass("Password: ").strip()
    server = input(f"Server [{default_server}]: ").strip() or default_server

    if not login_raw.isdigit():
        raise SystemExit("Login must be a number")
    if not password:
        raise SystemExit("Password is required")
    if not server:
        raise SystemExit("Server is required")

    login = int(login_raw)
    print()
    print(f"Connecting login={login} server={server} ...")

    api.shutdown()
    attached = False
    if path:
        attached = bool(api.initialize(Path(path).as_posix(), timeout=timeout))
    if not attached:
        attached = bool(api.initialize(timeout=timeout))

    if attached:
        print("Attached to terminal OK")
        ok = api.login(login, password=password, server=server, timeout=timeout)
        if not ok:
            print(f"login() failed: {api.last_error()}")
            api.shutdown()
            # Fall through to initialize-with-credentials
            attached = False
        else:
            acc = api.account_info()
            if acc is None:
                print(f"login returned OK but no account info: {api.last_error()}")
                api.shutdown()
                raise SystemExit(1)
            print(f"SUCCESS connected login={acc.login} server={acc.server} balance={acc.balance}")
            positions = api.positions_get() or []
            print(f"open positions: {len(positions)}")
            api.shutdown()
            raise SystemExit(0)

    kwargs = {
        "login": login,
        "password": password,
        "server": server,
        "timeout": timeout,
    }
    if path:
        ok = api.initialize(Path(path).as_posix(), **kwargs)
    else:
        ok = api.initialize(**kwargs)

    if not ok:
        print(f"initialize(login=...) failed: {api.last_error()}")
        print("Check: only GBE terminal open, Python enabled, correct password/server.")
        raise SystemExit(1)

    acc = api.account_info()
    if acc is None:
        print(f"Connected but no account info: {api.last_error()}")
        api.shutdown()
        raise SystemExit(1)

    print(f"SUCCESS connected login={acc.login} server={acc.server} balance={acc.balance}")
    positions = api.positions_get() or []
    print(f"open positions: {len(positions)}")
    api.shutdown()
