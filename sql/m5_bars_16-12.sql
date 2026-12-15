-- m5_bars: closed broker M5 OHLC for offline G1/G2 (log-only; bot housekeep).
-- Idempotent: safe to run again.

create table if not exists public.m5_bars (
  bar_utc     timestamptz primary key,   -- פתיחת הנר ב-UTC
  open        numeric not null,
  high        numeric not null,
  low         numeric not null,
  close       numeric not null,
  tick_volume integer,
  spread      integer,
  symbol      text not null default 'XAUUSD',
  created_at  timestamptz not null default now()
);
alter table public.m5_bars enable row level security;   -- כמו range_live: בלי policies, רק service role
