# 3.4 FeedGap: broker price vs Pine price (entry, lock, exit)

**Status:** pending. Next upload together with 3.12 (`cursor_prompt_pine_lock_sync_08-12.md`).
**Type:** log only. No behaviour change. No `.env` switch. Always on.
**Code base:** commit `52c1a4e` (bot.py, lock.py, bot_events.py, mt5_client.py).

## Why

16.12 check (`botML/scripts/lock_miss_broker.py`, `botML/reports/lock_miss_broker_16-12.csv`):
in 17 trades Pine locked and the bot did not. Using Vantage M1 bars, the broker price **never reached
the bot's 40% line** in 15 of them. It missed by 0.00$ to 0.73$ (median about 0.09$).
So the cause is the OANDA vs Vantage feed gap, not a rejected SL and not slip.
3.12 fixes the result. This item measures the gap on every trade so we can see how often it happens and how large it is.

## What to log

Three phases. Each phase writes one log line and one `bot_events` row (`kind=feed_gap`, same fields in `data`).
`sg = +1` long, `-1` short. All gaps are signed so that **positive = broker better for us**.

### 1. phase=entry (in `open_signal`, reuse the tick that `slip_ok` already reads, no new MT5 call before `order_send`)
```
FeedGap trade=<id> phase=entry pine_entry=<entry> bid=<..> ask=<..> spread=<ask-bid> gap_mid=<sg*((bid+ask)/2-entry)> age_s=<now-(entry_time+5m)>
```
Emit **after** `order_send` returns (values captured before, written after).

### 2. phase=lock (in `lock.manage_lock`, once per trade)
Trigger: webhook `lock_state == 'locked'` and `bot_lock_state` is still `none`, first time seen for this trade.
Use the M1 bars that `_m1_hit_40` already fetched (pass them back or fetch once more, after the lock logic, never before it).
```
FeedGap trade=<id> phase=lock trig40=<entry+sg*0.4*|tp-entry|> broker_best=<max high (long) / min low (short) since entry_time+5m>
        reach=<sg*(broker_best-trig40)> bid=<..> ask=<..> pine_lock_sl=<lock_sl> pine_exit_at=<exit_time or null> bot_m1_hit=<0|1>
```
`reach < 0` = broker never touched the 40% line (feed gap). `reach >= 0` and `bot_m1_hit=0` = detection/timing.
Keep a set in memory (like `_m1_scan_logged`) so it logs once per trade.

### 3. phase=exit (in `sync_trade`, next to the existing `close` event)
```
FeedGap trade=<id> phase=exit mt5_reason=<..> mt5_close=<mt5_close_price> pine_status=<status> pine_reason=<exit_reason>
        level=<orig_stop|tp|bot_lock_sl|market> gap_level=<sg*(mt5_close-level_price)>
```
`level` = which price the broker close matches (within 0.05$). `market` if none.

## Rules
- No MT5 call and no Supabase write before `order_send`.
- Every error: `log.debug`, continue. Never block, never crash.
- No new DB column. `bot_events` only.

## Tests (`test_feedgap.py`)
1. entry: line written after a mocked `open_market`, gap_mid sign correct for long and short.
2. lock: webhook locked + bot none → one event; second poll → no new event.
3. lock: reach negative when bars stay 0.1$ short of trig40.
4. lock: bot already locked → no event.
5. exit: level=tp when close equals tp; market otherwise.
6. bot_events failure does not raise.

## Check after deploy
```sql
select ts, data->>'phase' phase, data->>'reach' reach, data->>'gap_mid' gap_mid, msg
from bot_events where kind='feed_gap' order by ts desc limit 50;
```
Every opened trade has a `phase=entry` row. Every Pine lock without a bot lock has a `phase=lock` row.

---

## Cursor prompt

```
Implement spec specs/pending/feedgap_3-4_16-12.md (item 3.4 FeedGap). Log only, no behaviour change.

Files: bot.py, lock.py, new test_feedgap.py. Do not touch filters, lot, lock decisions, slip gate.

1. bot.py open_signal: slip_ok already reads mt5.tick(symbol) (around line 585). Keep that bid/ask.
   After mt5.open_market(...) returns (around line 1023), log and bot_events.emit("INFO","feed_gap",...)
   with phase=entry, pine_entry, bid, ask, spread, gap_mid=sg*((bid+ask)/2-entry), age_s.
   No extra MT5/Supabase call before order_send.

2. lock.py manage_lock: after the existing _m1_hit_40 check, if trade.get("lock_state")=="locked"
   and bot_lock_state is "none" and trade id not in a module set _feedgap_lock_logged:
   compute trig40, broker_best from the same M1 bars (refactor _m1_hit_40 to also return the bars,
   or add a helper), reach=sg*(broker_best-trig40), bid/ask from mt5.tick, bot_m1_hit 0/1.
   Log "FeedGap ... phase=lock ..." and emit kind=feed_gap. Add id to the set.
   This must not change what manage_lock returns or does. If 3.12 (PINE_LOCK_SYNC) is implemented
   in the same upload, log BEFORE the 3.12 fallback runs.

3. bot.py sync_trade: next to the existing "close" bot_events.emit (around line 1450), emit phase=exit
   with mt5_reason, mt5_close, pine_status, pine_reason, level (orig_stop|tp|bot_lock_sl|market,
   match within 0.05) and gap_level.

4. Wrap every FeedGap block in try/except → log.debug. Never raise.

5. test_feedgap.py: the 6 tests listed in the spec.

Run all tests. Commit only the changed files (bot.py lock.py test_feedgap.py), never git add -A.
```
