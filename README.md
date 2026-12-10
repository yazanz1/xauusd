# xauusd

## range_live / RANGEV

Added 10.12.2026. Spec: `specs/pending/range_live_rangev_10-12.md`. SQL (already applied): `sql/range_live_10-12.sql`.

`range_live.py` measures the gold daily range from the broker's own MT5 data. The day is the broker
server day (00:00 server = 17:00 New York).

What it writes:

- **`range_live` table** — one row per minute from the housekeep loop (upsert on `ts`, the UTC minute):
  `server_day`, `last_bar_utc`, `day_open`, `day_high`, `day_low`, `last_price`, `range_sofar`,
  `pos_in_range`, `v`, `atr_d`, `adr_d`, `range_ratio`, `on_range`, `ib_range`, `atr15`.
  No row while the server day has no closed M1 bar (weekend, daily break).
- **`wick_strategy`, on every opened trade** — the same numbers at the signal bar close
  (`entry_time` + 5 min): `range_server_day`, `range_calc_at`, `range_day_high`, `range_day_low`,
  `range_sofar`, `range_v`, `range_atr_d`, `range_adr_d`, `range_ratio`, `range_on`, `range_ib`,
  `shadow_rangev`.
- **RANGEV shadow** — log line `ShadowFilter rangev …` and a `bot_events` row
  (`kind=shadow_filter`, `data.filter=rangev`) for every opened trade.

Definitions:

| Item | Definition |
|---|---|
| `v` | `min(atr_d, adr_d)`: Wilder ATR(14) and mean(high − low) of the last 14 closed D1 bars before today. D1 bars with high − low ≤ 1.0 are ignored. |
| `range_sofar` | max(high) − min(low) of the server day's closed M1 bars (per trade: bars closed by `entry_time` + 5 min). |
| `range_ratio` | `range_sofar / v`. |
| RANGEV | would block when `RANGEV_LO <= range_ratio < RANGEV_HI`. |
| `on_range` | Range of M1 bars before 16:30 server (09:30 New York). |
| `ib_range` | Range of M1 bars 16:30–17:29 server. Null before 17:30 server. |

Before `order_send` the bot only reads the in-memory cache (no MT5 or Supabase call). If the cache
does not reach the signal bar close yet, the values are computed right after the fill.

Env keys (defaults in code):

| Key | Default | Meaning |
|---|---|---|
| `RANGE_LIVE` | `1` | `1` = write one row per minute to `range_live`; `0` = do not write. |
| `RANGEV_MODE` | `shadow` | `off` / `shadow` / `block`. Only `block` skips a signal. |
| `RANGEV_LO` | `0.75` | Lower bound of the band (included). |
| `RANGEV_HI` | `1.25` | Upper bound of the band (excluded). |

Rollback: set `RANGE_LIVE=0` and `RANGEV_MODE=off` in `.env`, then restart. With both off the bot
makes no `range_live` call at all and writes no `range_*` columns. No code change needed.

Tests: `python -m pytest` (`test_filters_live.py`, `test_range_live.py`, `test_section_9.py`).
