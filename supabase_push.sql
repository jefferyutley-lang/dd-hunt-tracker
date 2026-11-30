-- Web Push tables (applied via Supabase "push_notifications_tables")
create table if not exists public.push_subscriptions (
  id bigint generated always as identity primary key,
  endpoint text not null unique,
  p256dh text not null,
  auth text not null,
  username text not null,
  user_agent text,
  enabled boolean not null default true,
  created_at timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  last_success_at timestamptz,
  last_error text
);
create index if not exists push_subscriptions_username_idx on public.push_subscriptions (username) where enabled;

-- once-only guard: one row per notification (hunt:<id>, sunset:<YYYY-MM-DD>); the primary key makes double sends impossible
create table if not exists public.push_events (
  event_key text primary key,
  kind text not null,
  detail text,
  created_at timestamptz not null default now()
);

alter table public.push_subscriptions enable row level security;
alter table public.push_events enable row level security;
revoke all on public.push_subscriptions, public.push_events from anon, authenticated;
-- The app server uses the anon key (same as every other table); it needs exactly these operations.
grant select, insert, update, delete on public.push_subscriptions to anon;
grant select, insert, delete on public.push_events to anon;
grant all on public.push_subscriptions, public.push_events to service_role;
create policy push_subscriptions_select on public.push_subscriptions for select to anon using (true);
create policy push_subscriptions_insert on public.push_subscriptions for insert to anon with check (true);
create policy push_subscriptions_update on public.push_subscriptions for update to anon using (true) with check (true);
create policy push_subscriptions_delete on public.push_subscriptions for delete to anon using (true);
create policy push_events_select on public.push_events for select to anon using (true);
create policy push_events_insert on public.push_events for insert to anon with check (true);
create policy push_events_delete on public.push_events for delete to anon using (true);
