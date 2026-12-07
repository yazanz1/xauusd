-- Bot entry timing columns + pending-signal index (section timing / POLL_SEC=1).

alter table public.wick_strategy add column if not exists bot_seen_at timestamptz;
alter table public.wick_strategy add column if not exists bot_order_sent_at timestamptz;
alter table public.wick_strategy add column if not exists bot_filled_at timestamptz;

create index if not exists wick_strategy_pending_idx
  on public.wick_strategy (created_at)
  where copied_at is null and mt5_ticket is null;
