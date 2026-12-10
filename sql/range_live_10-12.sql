-- range_live (applied on Supabase 10.12.2026 as migration "range_live_10_12").
-- Live daily range computed on the VPS from MT5 + RANGEV shadow columns on wick_strategy.
-- Idempotent: safe to run again.

-- 1. One row per minute, written by range_live.py (service role key; RLS on, no public policies).
create table if not exists public.range_live (
  ts            timestamptz primary key,   -- UTC minute of the snapshot (seconds = 0)
  server_day    date not null,             -- broker server date; the day starts 00:00 server = 17:00 New York
  last_bar_utc  timestamptz,               -- open time (UTC) of the last CLOSED M1 bar used
  day_open      numeric,                   -- open of the first M1 bar of the server day
  day_high      numeric,                   -- max high of closed M1 bars of the server day
  day_low       numeric,                   -- min low  of closed M1 bars of the server day
  last_price    numeric,                   -- close of the last closed M1 bar
  range_sofar   numeric,                   -- day_high - day_low
  pos_in_range  numeric,                   -- (last_price - day_low) / range_sofar, 0..1 (null if range_sofar = 0)
  v             numeric,                   -- min(atr_d, adr_d)
  atr_d         numeric,                   -- Wilder ATR(14) of D1 bars up to and including yesterday
  adr_d         numeric,                   -- simple mean of (high - low) of the last 14 D1 bars, up to yesterday
  range_ratio   numeric,                   -- range_sofar / v
  on_range      numeric,                   -- range from day start until 09:30 New York (16:30 server)
  ib_range      numeric,                   -- range 09:30-10:30 New York (16:30-17:30 server); null before 17:30 server
  atr15         numeric,                   -- Wilder ATR(14) of M15 bars (atr15.get(now))
  created_at    timestamptz not null default now()
);
create index if not exists range_live_day_idx on public.range_live (server_day);
alter table public.range_live enable row level security;

-- 2. Per-trade snapshot at the signal bar close (entry_time + 5 min), written after fill.
alter table public.wick_strategy
  add column if not exists range_server_day date,
  add column if not exists range_calc_at   timestamptz,  -- the cut-off used: entry_time + 5 min (UTC)
  add column if not exists range_day_high  numeric,
  add column if not exists range_day_low   numeric,
  add column if not exists range_sofar     numeric,
  add column if not exists range_v         numeric,
  add column if not exists range_atr_d     numeric,
  add column if not exists range_adr_d     numeric,
  add column if not exists range_ratio     numeric,
  add column if not exists range_on        numeric,
  add column if not exists range_ib        numeric,      -- null if the entry is before 17:30 server
  add column if not exists shadow_rangev   boolean;      -- true when RANGEV_LO <= range_ratio < RANGEV_HI
