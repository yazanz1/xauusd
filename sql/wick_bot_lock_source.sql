-- Optional: which path locked the trade (m1 broker bars vs pine webhook fallback).
alter table public.wick_strategy
  add column if not exists bot_lock_source text;
