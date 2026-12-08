-- Live entry filter columns (MINTP / FAR / ATR15) on wick_strategy.
-- Apply once on Supabase before relying on fill-payload writes.

alter table public.wick_strategy add column if not exists tp_dist numeric;
alter table public.wick_strategy add column if not exists far_dist numeric;
alter table public.wick_strategy add column if not exists shadow_far boolean;
alter table public.wick_strategy add column if not exists atr15 numeric;
alter table public.wick_strategy add column if not exists shadow_atr15 boolean;
