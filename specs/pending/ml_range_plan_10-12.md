# xaubot — Range + ML plan (opened 10-12-2026)

**This file is the single plan for the range / ML track.** It explains, from zero, what we build, in which order,
how each part works and how the parts talk to each other. Update the status board first on every change.
Companion files: `specs/pending/range_live_rangev_10-12.md` (spec), `specs/pending/cursor_prompt_range_live_10-12.md`
(Cursor prompt), `sql/range_live_10-12.sql` (applied). The bot work order stays in `bot_execution_plan_25-11.md`
(item 3.14 points here).

---

## 📍 Status board (10.12.2026)

Legend: ✅ done · 🧪 deployed, being measured · ⏳ ready, not deployed · ✍️ to write · ⏸ waiting for data · ⛔ dropped

| # | Step | Who | Status | Next |
|---|---|---|---|---|
| R1 | Supabase: table `range_live` + 12 `range_*` columns on `wick_strategy` | Claude | ✅ 10.12 (migration `range_live_10_12`) | — |
| R2 | `range_live.py` + RANGEV shadow in the bot | Cursor → Yazan | ✅ written 10.12 (48 tests pass, replay of 3.12 matched; not committed) | — |
| R3 | Review the diff (read-only) | Claude | ✅ 10.12 approved; one small fix recommended (covered_until) | commit the listed files only |
| R4 | Deploy to VPS (`RANGE_LIVE=1`, `RANGEV_MODE=shadow`, `HOUSEKEEP_SEC=55`) + acceptance checks | Yazan + Claude | 🧪 live 10.12 19:51 IL, commit `52c1a4e` (code `5181851`) | daily check; RANGEV decision after 4 weeks |
| M0 | Broker M1 export 1.11.2026 → today | Yazan | ✅ 10.12 (`gold data/XAUUSD_M1_202610260100_202612092357.csv`, to 9.12) | re-export from 10.12 in a few days |
| M1 | Build the training dataset (backtest v3.2 + v3.5 + live trades) | Claude | ✅ 10.12 (`botML/data`: v3.2, v3.5, live 1,053) | — |
| M2 | Train + walk-forward validation, acceptance test | Claude | ⛔ 10.12 failed (AUC 0.51–0.53; `botML/reports/m2_report_10-12.md`) | retry only with new information (4–6 weeks of live tags, calendar, slip/lock data) |
| M3 | Daily offline scoring of live trades (shadow, no bot change) | Claude | ⏸ paused (M2 failed) | — |
| M4 | Retrain with 3–4 weeks of live data; decide | Claude + Yazan | ⏸ | ~4 weeks after M3 |
| M5 | `ml_score.py` in the bot (shadow column first) | Cursor → Yazan | ⏸ | only if M4 passes |
| M6 | Monthly retrain cycle | Claude | ⏸ | after M5 |
| S1 | Loser subgroups B / C / D from decision trees (`botML/reports/segments_summary.md`) | Claude | ✅ 10.12; tracked daily on live (`daily_segments.py`) | spec + Cursor prompt for shadow B/C/D in the bot (pending Yazan) |

---

## 1. The idea in one page

1. **Measure, don't guess.** The bot computes the gold daily range itself from broker data, every minute, and stores it
   (`range_live`). Every trade it opens is tagged with the range context at the moment of the signal.
2. **Learn from what we already have.** We have 10,743 (v3.2) + 8,108 (v3.5) backtest trades over 14 months and ~1,000
   live trades. For each trade we know the conditions at entry and the result. A small model learns which conditions
   lead to winning and losing trades and gives every new trade a score between 0 and 1.
3. **Prove it before trusting it.** The model is always tested on months it never saw (walk-forward). It reaches the bot
   only if it improves results in both halves of the period and in both versions, then first as shadow, then as
   **lot size** (half lot on low scores), never as a hard block at first.
4. **Keep it fresh.** Retrain every month with the newest live trades. Keep every model version and its report.

---

## 2. Architecture (how the parts talk)

```
   OANDA feed ─► TradingView Pine v3.2 (layout bot2) ─► webhook ─► Supabase wick_strategy (signal row)
                                                                          │
   Broker MT5 ◄──────────────── bot.py (VPS) ◄─────────────────────────────┘ polls new rows (1 s)
      │                           │
      │ M1 / M15 / D1 bars        ├─ range_live.py  (every minute, housekeep loop)
      └──────────────────────────►│     ├─ writes 1 row/min ─────────────► Supabase range_live
                                  │     └─ in-memory cache (day high/low, V, ON, IB)
                                  │
                                  ├─ open_signal(): reads the cache at entry_time+5m (no MT5 call)
                                  │     → range_sofar, range_ratio, shadow_rangev
                                  │     → after fill: writes range_* columns ─► Supabase wick_strategy
                                  │
                                  └─ (later, M5) ml_score.py: score = model(features) ─► ml_score column

   Claude (offline, cloud):  Supabase (wick_strategy, range_live) + broker M1 history + tick backtest
        → dataset → train → walk-forward report → model file (JSON) → project + C:\xaubot\ml_models\
```

Rules: the bot never trains anything. Training happens offline (Claude). The bot only computes numbers and, later,
evaluates a fixed model file. Nothing in this track may slow down order_send.

---

## 3. range_live.py — full logic from zero

Exact definitions: spec section 3. Summary of how it works:

**3.1 Clocks.** Broker bars carry server time (server = New York + 7h = Israel time). Convert with
`mt5.server_utc_offset()` exactly like `atr15.refresh()`. The trading day = server day: 00:00 server (17:00 NY) to 23:59.

**3.2 Once a day (startup and at each new server day) — V.**
Load ≥ 40 closed D1 bars before today, drop bars with high−low ≤ 1$. ATR14 (Wilder) and ADR14 (mean high−low).
V = min(ATR14, ADR14). V is "the normal daily range" and does not change during the day.

**3.3 Every minute (housekeep loop) — the intraday cache.**
Pull only the new closed M1 bars of today. Update: day open, running high, running low, last close; ON high/low
(bars before 16:30 server); IB high/low (16:30–17:29 server); and a list of (bar close time, running high, running low)
so any past minute of today can be looked up without calling MT5 again.

**3.4 Every minute — the snapshot row** written to `range_live`:
range_sofar = high − low; range_ratio = range_sofar / V; pos_in_range = where the price sits in today's range (0..1);
on_range; ib_range (after 17:30 server); atr15; plus V, ATR14, ADR14.

**3.5 At every new signal — the trade tag.**
cut-off = entry_time + 5 min (close of the Pine 5m signal bar). From the cache: high/low up to the cut-off →
range_sofar, ratio, ON, IB at that moment. RANGEV shadow: would_block when 0.75 ≤ ratio < 1.25.
Nothing is blocked (RANGEV_MODE=shadow). After the fill, all values are written to the trade row.
If the cache is not ready, the values are computed after the fill — never before the order.

**3.6 Failure behaviour.** Any MT5 / Supabase error: log, leave values empty, continue. Never block, never crash.

**3.7 Why the bot computes it (not TradingView).** Same data source as the backtest (broker bars), exact values at
the moment of entry, no dependency on OANDA or TradingView.

---

## 4. The training dataset (M0–M1)

**4.1 One row = one trade.** Sources:
| Source | Trades | Result column |
|---|---|---|
| Tick backtest v3.2, 1.10.2025–30.11.2026 | 10,743 | usd at 0.3 lot (tick simulation) |
| Tick backtest v3.5, same period | 8,108 | usd at 0.3 lot × lot multiplier |
| Live `wick_strategy` (closed) | ~1,000 and growing | `usd_0_3` (Pine) and `mt5_profit` (MT5) |

For historical trades the range features are **recomputed from broker M1 bars** with exactly the range_live rules,
so history and live use the same numbers. Live trades after R4 use the stored `range_*` columns directly; for live
trades before R4, recompute from the M1 export (M0).

**4.2 Features — only what is known at the signal bar close (no look-ahead).**
| Group | Features |
|---|---|
| Range (range_live) | range_sofar, range_ratio (= sofar / V), V, ATR14_D, ADR14_D, ON range, IB range (or "not yet"), pos_in_range, minutes since day start |
| Volatility | ATR15, ATR15 / V |
| Trade geometry | colour (yellow / London / NY), direction, tp_dist, stop distance, far_dist (entry vs broken level), level index from origin |
| Trend context | distance from EMA50 on M5 / M15 / H1 (in ATR units), H4 close vs EMA50 side |
| Day context | yesterday's D1 body / ATR, trades already taken today and their running result, other book open (yes / no) |
| Time | server hour, day of week, session (Asia / London / NY) |

Excluded on purpose: anything after the entry (MFE, exit, duration), calendar dates, prices in absolute dollars.

**4.3 Labels.**
- Main: `win` = 1 if the trade's net result > 0.
- Secondary (for reporting): net USD and R-multiple (result / stop risk).

---

## 5. Training and validation (M2) — the "formula"

**5.1 Model.** Gradient boosted trees (LightGBM / scikit-learn HistGradientBoosting), small and shallow:
≤ 200 trees, depth ≤ 3, ≥ 50 trades per leaf. Output: probability of a winning trade = `ml_score` (0..1).
Shallow trees = a readable set of rules ("if ratio is 0.8–1.2 and ATR15 is high and it is a NY long → lower score").
Baseline to beat: a logistic regression on the same features, and "no model".

**5.2 Walk-forward (the only test that counts).**
Train on months 1..k → score month k+1 → slide one month → repeat to the end. Every reported number comes from
months the model did not see. Thresholds (e.g. the bottom 20% score) are also chosen only from training months.

**5.3 The decision rule tested.** For each test month: trades with a score in the bottom 15–20% of the training
distribution get **half lot** (variant B: skipped). Compare with the base.

**5.4 Acceptance — all must hold:**
1. Net profit higher than base in **both halves** (H1 = 10.2025–04.2026, H2 = 05.2026–11.2026) and in **both
   versions** (v3.2 and v3.5).
2. Max drawdown not higher than base.
3. Better than base in ≥ 60% of test months.
4. Stable: moving the threshold from 15% to 25% does not flip the result.
5. Beats the logistic-regression baseline.
If it fails → we record the result here and stop the ML track (range_live and RANGEV shadow keep running).

**5.5 Outputs of M2:** report (`specs/ml_report_<date>.md`): feature importance, per-month table, both versions,
both halves; model file `ml_models/model_<date>.json`; a list of 20 test vectors with expected scores.

---

## 6. Live shadow (M3–M4)

- **M3:** every trading day Claude scores the day's live trades from Supabase with the frozen model and adds them
  to a running table: score, Pine result, MT5 result. No bot change.
- **M4 (after 3–4 weeks):** retrain with the new live trades, re-run section 5 and compare: do low-score live
  trades really lose? Decision with Yazan: go to M5 / retrain longer / stop.

---

## 7. In the bot (M5) — only if M4 passes

- New module `ml_score.py`: loads `ml_models/model_<date>.json` at startup and evaluates the trees in pure Python
  (no new packages on the VPS). Input = the same features, taken from range_live's cache and the trade row.
- Must reproduce the 20 test vectors exactly (unit test).
- Writes `ml_score`, `ml_model`, `shadow_ml` to `wick_strategy` (new columns, SQL at that time).
- `ML_MODE=off | shadow | lot` — `lot` = half lot below the threshold. Starts as shadow.
- Same rules as all filters: no MT5 calls before order_send, never crash, rollback by `.env`.

---

## 8. Retrain cycle (M6)

- Monthly (first weekend of the month): rebuild the dataset with the new month, re-run walk-forward, compare with the
  current model. Replace only if the new model passes section 5.4 and is not worse on the last 3 months.
- Every model is kept: `ml_models/model_<date>.json` + report. Rollback = point `ML_MODEL` in `.env` to the previous file.

---

## 9. Who does what

| Who | Does |
|---|---|
| Yazan | Gives prompts to Cursor, sends diffs, deploys to the VPS, edits `.env`, exports MT5 data, approves decisions |
| Cursor | Writes bot code from the prompts (range_live.py now; ml_score.py later) |
| Claude | SQL on Supabase, dataset, training, validation reports, daily shadow scoring, reviewing diffs, prompts |

---

## 10. Risks

| Risk | Handling |
|---|---|
| Overfitting (the model memorises the past) | Walk-forward only, shallow trees, acceptance in both halves and both versions |
| Market regime change (e.g. Jan–Apr 2026) | Monthly retrain; acceptance on the last 3 months |
| Backtest ≠ live (entry slip, exits) | Live trades weighted in M4; report Pine and MT5 separately |
| Data mismatch history vs live | Same range_live definitions for both; unit tests on the boundaries |
| Latency | Cache only before the order; model evaluation in pure Python (< 1 ms) |

---

## 11. Log
| Date | What |
|---|---|
| 10.12.2026 | Plan opened. R1 done (SQL applied). R2 prompt ready. Evidence for RANGEV: spec section 2. |
| 10.12.2026 | R2 done by Cursor (D1 lookback 70 days instead of 45: V within 0.68$ of full history). R3 review: approved. Notes: pre-order cache hit only ~1 in 8 signals (bot sees signals ~8 s after bar close, housekeep is once a minute) — fine for shadow, must change before RANGEV block; covered_until fix; HOUSEKEEP_SEC=55. |
| 10.12.2026 19:51 | R4 deployed. First checks: start event commit=52c1a4e, range_live=1, rangev_mode=shadow, housekeep_sec=55. range_live rows every minute. First 2 trades (yellow + NY short, 17:45 UTC bar) tagged: range_sofar 127.99, V 105.312 (v3.5 Pine note 105.9), ratio 1.215 → shadow_rangev=true. |
| 10.12.2026 20:10 | M1 backtest datasets built in `botML/` (README = column dictionary): v3.2 10,743 trades, v3.5 8,108, 36 core + 109 extended features, labels y_*. V recomputed exactly like range_live (10.12: 105.312 = bot). Live builder ready, waiting for the export. |
| 10.12.2026 20:30 | M1 live dataset built (1,053 trades). M2 run: trees + logistic, core (live-computable) and full features, win/lose and R targets, walk-forward and leave-one-month-out, half lot on bottom 15–25%. **Failed acceptance**: AUC 0.51–0.53; the 'worst' 20% were net profitable in 14 of 16 combinations; R model +3K on v3.2 but −9/−10K on v3.5; live check inconsistent. Top feature in both versions: range_ratio (supports the RANGEV shadow). ML paused; range_live + RANGEV continue. |
| 10.12.2026 20:50 | Decision-tree subgroups (depth 3, ≥150 trades/leaf, trained on one half, tested on the other, both versions). Loser groups that hold everywhere: B (stop ≤ 11.1$ & yday body ≤ 0.92 ATR & after 18:50), C (TP/ATR15 ≤ 0.66 & FAR/ATR15 > 0.67), D (ATR15 ≤ 34.8 & TP/V ≤ 0.048 & FAR > 7.77$). Blocking all three: v3.2 62.7K→73.5K (+17%), v3.5 104.8K→119.6K (+14%), 10–11/14 months better, DD unchanged. Upper bound (found on the same 14 months). Added to the daily status (B, C, D, all three vs base, Pine + MT5, v3.2 + v3.5). |
