# range_live + RANGEV shadow (range so far between 75% and 125% of V) — spec, 10-12-2026

Status: SQL applied on Supabase 10.12 (migration `range_live_10_12`). Code not written yet.
Cursor prompt: `specs/pending/cursor_prompt_range_live_10-12.md`. SQL file: `sql/range_live_10-12.sql`.

## 1. Purpose
1. **Measure the daily range live, from the broker's own data.** Every minute the bot writes the server-day high/low,
   the range so far, V, the overnight range (ON), the first New York hour range (IB) and ATR15 to `range_live`.
   This replaces reading the Daily Range indicator (OANDA data) and builds a clean dataset for a later ML model.
2. **Tag every opened trade** with the same numbers at the moment of the signal, so live results can be split by
   "how much of its normal range had the day already made when we entered".
3. **First shadow rule, RANGEV:** would block entries when 0.75 <= range_so_far / V < 1.25. Shadow only: nothing is blocked.

## 2. Evidence (tick backtest, 1.10.2025–30.11.2026, net USD, 0.3 lot)
Grouped by range so far at the signal bar close divided by V:

| range so far / V | v3.2 trades | v3.2 net | v3.2 H1 / H2 | v3.5 net | v3.5 H1 / H2 |
|---|---|---|---|---|---|
| < 0.25 | 649 | +5,015 | +3.1K / +1.9K | +9,926 | +5.5K / +4.5K |
| 0.25–0.50 | 2,142 | +24,379 | +7.2K / +17.2K | +24,900 | +12.8K / +12.1K |
| 0.50–0.75 | 2,502 | +20,664 | +5.9K / +14.8K | +25,078 | +12.7K / +12.4K |
| **0.75–1.00** | 2,120 | **−11,861** | −8.6K / −3.3K | +12,015 | +12.7K / −0.7K |
| **1.00–1.25** | 1,171 | **−939** | +0.3K / −1.2K | +539 | +2.9K / −2.3K |
| ≥ 1.25 | 2,159 | +25,446 | +19.8K / +5.7K | +32,366 | +21.0K / +11.3K |

H1 = 10.2025–04.2026, H2 = 05.2026–11.2026.

- v3.2 (live): the 0.75–1.25 band loses −12.8K and is negative in both halves.
- v3.5 (shadow): the band is +12.6K overall but −3.0K in H2. Not consistent across versions, hence shadow only.
- Checked and rejected: "the day already exceeded V" (positive in both versions and halves) and
  "quiet London morning, range by 10:00 < 40$" (positive).
- Related earlier finding: the Gann quant study found a weak band at 0.52–0.76 of ADR (`gann_levels_quant_study_02-12.md`).

## 3. Definitions (must match the backtest exactly)
| Item | Definition |
|---|---|
| Server day | Broker server date. The day starts 00:00 server = 17:00 New York (server = NY + 7h, equal to Israel time). MT5 D1 bars are exactly this day. |
| D1 bars used | Closed D1 bars before today. Ignore any D1 bar with high − low ≤ 1.0 (the Sunday stub). Load ≥ 40 bars. |
| atr_d | Wilder ATR(14) on True Range of the D1 bars, value at yesterday's bar (seed = SMA of the first 14 TRs, then atr += (tr − atr) / 14). |
| adr_d | Simple mean of (high − low) of the last 14 D1 bars up to yesterday. |
| V | min(atr_d, adr_d). Same formula as v3.3/v3.5 Pine and Daily Range v1.0. |
| range so far (per trade) | max(high) − min(low) of the server day's M1 bars whose close ≤ entry_time + 5 min. entry_time is the open time of the Pine 5m signal bar, so entry_time + 5 min is that bar's close. |
| range so far (per minute) | Same, using all M1 bars of the day closed at the snapshot time. |
| ratio | range_sofar / V (null if V is missing or ≤ 0). |
| RANGEV would_block | RANGEV_LO ≤ ratio < RANGEV_HI (defaults 0.75 and 1.25; 0.75 included, 1.25 excluded). |
| ON | Range of the server day's M1 bars before 16:30 server (09:30 NY). |
| IB | Range of M1 bars 16:30–17:30 server (09:30–10:30 NY). Null before 17:30 server. |
| ATR15 | Existing `atr15.get()` value. |

## 4. Database (already applied)
- Table `range_live`: ts (PK, UTC minute), server_day, last_bar_utc, day_open, day_high, day_low, last_price,
  range_sofar, pos_in_range, v, atr_d, adr_d, range_ratio, on_range, ib_range, atr15, created_at.
- New nullable columns on `wick_strategy`: range_server_day, range_calc_at, range_day_high, range_day_low,
  range_sofar, range_v, range_atr_d, range_adr_d, range_ratio, range_on, range_ib, shadow_rangev.
- The bot writes with SUPABASE_SERVICE_ROLE_KEY, which bypasses RLS. No policies are needed.

## 5. Out of scope (must not change)
Slip gate, lot size, lot_mult, lock logic (lock.py), MINTP / FAR / ATR15 filters, exit logic, Pine exit sync,
the order of the existing checks in open_signal. No new order_send. Nothing is blocked unless RANGEV_MODE=block.

## 6. Risks and how they are handled
| Risk | Handling |
|---|---|
| Extra latency before order_send | Use the module cache (updated every minute in housekeep). Pre-order cost target < 50 ms. If the cache is stale, compute after the fill, like the ATR15 post-fill refresh. |
| MT5 call fails or returns no bars | Log WARNING, leave values null, never block, never crash the loop. |
| Server-time conversion errors | Reuse mt5.server_utc_offset() and the same conversion as atr15.refresh(). Unit test the day boundary. |
| Broker vs OANDA difference | Expected: a few dollars. The bot uses its own broker data on purpose (it matches the backtest data). |
| Table growth | ~1,400 rows per trading day (~0.5M per year). Fine for Postgres; cleanup can come later. |

## 7. Acceptance checks after deploy
1. `range_live` gets one row per minute during market hours; ts values are whole minutes; no duplicates.
2. range_sofar matches "Range so far" of Daily Range v1.0 in layout bot3 within a few dollars, and V matches the
   `V=` value in the v3.5 note within a few dollars.
3. Every newly opened trade has range_* columns filled and shadow_rangev true/false, plus a
   `ShadowFilter rangev ...` log line and a bot_events row (kind shadow_filter, data.filter = "rangev").
4. Median bot_seen → order_sent latency does not increase (TIMING_LOG lines).
5. After 4 weeks: Pine (usd_0_3) and MT5 (mt5_profit) results split by shadow_rangev, compared with section 2.

## 8. Rollback
`.env`: RANGE_LIVE=0 and RANGEV_MODE=off, then restart. No code change needed. Full rollback: git tag of the
previous deploy (see VPS_UPDATES.md).

## 9. Next steps that this enables
- Refit the Daily Range end-of-day estimate on broker data (on_range, ib_range, v → final range).
- Train a small ML model on range_live + the trade tags (which trades win in which range context), validated on a
  period it did not see. Only after a few weeks of clean data.
