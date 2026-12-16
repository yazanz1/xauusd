# Cursor prompt: range_live.py + RANGEV shadow — 10-12-2026

Spec: `specs/pending/range_live_rangev_10-12.md` (read it first; section 3 has the exact definitions).
SQL: `sql/range_live_10-12.sql` — **already applied on Supabase on 10.12**, do not run it again from code.

```
Task in xaubot (wick bot, MAGIC 260860, table wick_strategy): add a module range_live.py that computes the gold
daily range live from MT5, writes a snapshot every minute to the Supabase table range_live, tags every opened
trade with the range context, and adds a new shadow filter RANGEV.

HARD CONSTRAINTS
- Do NOT change: slip gate, lot size, lot_mult, lock.py, MINTP / FAR / ATR15 logic, exit logic, Pine exit sync,
  the order of the existing checks in open_signal, timing of order_send.
- No new order_send. Nothing is blocked unless RANGEV_MODE=block (default is shadow).
- range_live must never crash or stall the main loop: every MT5 / Supabase call in it is wrapped,
  logs the exception and returns None / skips.
- Follow the existing style of atr15.py (module-level cache, UTC-aware datetimes) and filters_live.py
  (pure helpers, no I/O).

1. ENV (add to .env.example with one-line comments; defaults in code in brackets)
   RANGE_LIVE=1          [1]       # 1 = write one row per minute to range_live; 0 = do not write
   RANGEV_MODE=shadow    [shadow]  # off | shadow | block  (parse with the existing _filter_mode)
   RANGEV_LO=0.75        [0.75]
   RANGEV_HI=1.25        [1.25]
   Add the four values to the startup banner log line.

2. NEW FILE range_live.py
   Time handling
   - All public functions take and return UTC-aware datetimes.
   - Broker bar.time is server clock. Convert exactly like atr15.refresh():
       open_utc = datetime.fromtimestamp(bar.time, tz=utc) - mt5.server_utc_offset(symbol)
   - server_day(dt_utc) = (dt_utc + server_utc_offset).date()
   - Server minute-of-day = (dt_utc + offset).hour * 60 + minute. ON cut-off = 16:30 server (990),
     IB window = [16:30, 17:30) server (990..1049).

   a) Daily part — refresh_daily(mt5, symbol)
      - Call at startup and whenever server_day(now) changes.
      - copy_rates D1 for the last 45 days, keep only CLOSED bars of days before today,
        drop bars with high - low <= 1.0.
      - atr_d: Wilder ATR(14) on True Range — REUSE atr15.true_ranges() and atr15.wilder_atr(), take the last value.
      - adr_d: mean(high - low) of the last 14 bars.
      - v = min(atr_d, adr_d). Cache (server_day, atr_d, adr_d, v). If fewer than 15 bars: v = None + WARNING.

   b) Intraday part — refresh_intraday(mt5, symbol, now_utc)
      - Keep an incremental cache for the current server day: day_open, day_high, day_low, last_close,
        last_bar_utc, on_high/on_low (bars before 16:30 server), ib_high/ib_low (bars 16:30–17:29 server),
        and a list of (bar_close_utc, running_high, running_low) for per-trade cut-offs.
      - Pull only M1 bars newer than last_bar_utc (first call of the day: from the server-day start).
        Use only CLOSED bars (bar open + 1 min <= now_utc).
      - Reset everything when the server day changes.

   c) Lookups
      - extremes_until(cutoff_utc) -> (high, low) | None: running high/low over the day's M1 bars whose
        close <= cutoff_utc. Served from the cache; if the cache does not reach cutoff_utc yet, return None.
      - snapshot(mt5, symbol, now_utc) -> dict with exactly the range_live columns:
        ts (now floored to the minute), server_day, last_bar_utc, day_open, day_high, day_low, last_price,
        range_sofar, pos_in_range, v, atr_d, adr_d, range_ratio, on_range, ib_range (None before 17:30 server),
        atr15 (atr15.get(now_utc)). Round prices and ranges to 3 decimals.

   d) Pure helpers — add to filters_live.py
      range_ratio(sofar, v) -> float | None        # None if either is None or v <= 0
      is_rangev(ratio, lo, hi) -> bool | None       # None if ratio is None; True when lo <= ratio < hi
      pos_in_range(price, low, high) -> float | None

3. bot.py — housekeep loop (the existing HOUSEKEEP_SEC=60 loop)
   - range_live.refresh_daily() if the server day changed; range_live.refresh_intraday(now).
   - If RANGE_LIVE=1: row = range_live.snapshot(...); upsert into range_live (on_conflict="ts") through the
     existing _sb_call wrapper. One upsert per minute at most.
   - Any exception: log.exception("range_live housekeep failed") and continue.
   - Also call refresh_intraday() at startup (after atr15.refresh).

4. bot.py — open_signal: place the RANGEV check right after the ATR15 block and before preopen
   entry_ts = parse_ts(trade["entry_time"]); cutoff = entry_ts + timedelta(minutes=5)
   ext = range_live.extremes_until(cutoff)            # cache only, no MT5 call here
   if ext: sofar = high - low; v = range_live.v(); ratio = filters_live.range_ratio(sofar, v)
   rv = filters_live.is_rangev(ratio, RANGEV_LO, RANGEV_HI)
   - RANGEV_MODE=block and rv is True:
       finalize_skip_signal(db, trade, f"rangev ratio={ratio:.2f}", bot_seen_at=seen_at, extra=<range_* dict>)
       log.info("Filter rangev BLOCK trade=%s color=%s ratio=%.2f", ...); return False
   - If ext is None (cache not up to date): do NOT call MT5 before the order; rv = None, and compute after the fill
     (step 5), like the atr15 post-fill refresh.
   - Target: this block adds < 50 ms before order_send.

5. After a successful fill
   - If ext was None: range_live.refresh_intraday(mt5, symbol, utcnow()) then retry extremes_until(cutoff),
     recompute ratio / rv. Wrap in try/except.
   - Add to the existing fill payload (and to the optional-columns fallback list):
       range_server_day (ISO date), range_calc_at (cutoff ISO), range_day_high, range_day_low, range_sofar,
       range_v, range_atr_d, range_adr_d, range_ratio, range_on, range_ib (None if cutoff < 17:30 server),
       shadow_rangev (rv).
     range_on / range_ib = the ON / IB ranges as known at the cutoff (from the cache).
   - _emit_shadow_filters: new block when RANGEV_MODE == "shadow" and rv is not None, same shape as atr15:
       msg = f"ShadowFilter rangev trade={tid} color={color} sofar={sofar} v={v} ratio={ratio} lo={lo} hi={hi} would_block={0|1}"
       log.info(msg); bot_events.emit("INFO", "shadow_filter", msg, trade_id=tid,
         data={"filter": "rangev", "sofar": .., "v": .., "ratio": .., "lo": .., "hi": .., "would_block": ..})
     Add the new parameters to its signature.

6. Tests (test_filters_live.py, plus a new test_range_live.py with a fake MT5 object)
   - range_ratio: normal, v=None, v=0.
   - is_rangev boundaries: 0.7499 False, 0.75 True, 1.2499 True, 1.25 False, None -> None.
   - pos_in_range: low, high, middle, zero range.
   - V on a fixed D1 series (including one bar with high-low <= 1.0 that must be ignored) equals a hand-computed value.
   - Server-day boundary: bars at 23:59 and 00:00 server go to different days.
   - extremes_until: cut-off in the middle of the day returns the running high/low up to that bar only.
   - ON / IB windows with a server offset of +2h and +3h.
   Run the whole test suite.

7. Docs and delivery
   - Add a short "range_live / RANGEV" section to README.md (what it writes, env keys, rollback).
   - Add ONE new entry to VPS_UPDATES.md (do not edit existing entries).
   - Do NOT push. Reply with: changed files, the full diff, test output, and the exact .env lines to add on the VPS.
```

## After Cursor finishes
1. Send me the diff; I review it read-only before anything goes to the VPS.
2. VPS `.env`: `RANGE_LIVE=1`, `RANGEV_MODE=shadow`, `RANGEV_LO=0.75`, `RANGEV_HI=1.25`, then restart.
3. Rollback: `RANGE_LIVE=0`, `RANGEV_MODE=off`, restart.
