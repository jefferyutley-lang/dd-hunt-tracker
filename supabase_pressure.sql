-- Barometric pressure (DD Hunt Tracker).
-- NOT applied yet. Run once in the Supabase SQL editor (project fkkmjfzjhoigqwimmdcq) after Jeff approves the preview.
-- Additive only: new nullable columns + one new table. Existing rows and columns are untouched.
-- Safe to re-run.

-- 1) Per-record pressure, read at legal shooting time (30 min before sunrise at the farm) on the record's date.
--    pressure_inhg          pressure in inches of mercury, 2 decimals (Sikeston altimeter / Open-Meteo sea-level)
--    pressure_change_inhg   change vs the same time the previous day (inHg)
--    pressure_trend         Rising / Steady / Falling vs the previous day (+/-0.06 inHg)
--    pressure_observed_at   time of the reading actually used
--    pressure_source        'Sikeston KSIK', 'Open-Meteo', or 'manual' (typed by a member)
--    pressure_change_3h / _12h / _24h   change over the 3 / 12 / 24 hours before shooting time
--    pressure_change_plus_4h           change from shooting time to 4 hours later (during the hunt)
--    pressure_low_48h / pressure_high_48h   lowest / highest pressure from 48 h before to 24 h after shooting time
--    pressure_low_48h_hours / pressure_high_48h_hours   hours from shooting time to that low / high (negative = before)
--    pressure_phase         Falling / Bottom / Rising / Peak / Steady, or Pending until readings after the hunt exist
do $$
declare
  t text;
begin
  foreach t in array array['hunts', 'wildlife_surveys', 'season_daily_harvest'] loop
    execute format('alter table public.%I add column if not exists pressure_inhg numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_change_inhg numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_trend text', t);
    execute format('alter table public.%I add column if not exists pressure_observed_at timestamptz', t);
    execute format('alter table public.%I add column if not exists pressure_source text', t);
    execute format('alter table public.%I add column if not exists pressure_change_3h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_change_12h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_change_24h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_change_plus_4h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_low_48h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_low_48h_hours numeric(5,1)', t);
    execute format('alter table public.%I add column if not exists pressure_high_48h numeric(4,2)', t);
    execute format('alter table public.%I add column if not exists pressure_high_48h_hours numeric(5,1)', t);
    execute format('alter table public.%I add column if not exists pressure_phase text', t);
  end loop;
end $$;

-- 2) Hourly pressure curve: 48 h before through 24 h after legal shooting time for each hunt / survey / history day.
create table if not exists public.pressure_hourly (
  id bigint generated always as identity primary key,
  observed_at timestamptz not null,
  pressure_inhg numeric(5,3) not null,
  source text not null,
  created_at timestamptz not null default now(),
  unique (observed_at, source)
);

grant select on public.pressure_hourly to anon, authenticated;
grant all on public.pressure_hourly to service_role;
alter table public.pressure_hourly enable row level security;
drop policy if exists pressure_hourly_select on public.pressure_hourly;
create policy pressure_hourly_select on public.pressure_hourly
  for select to anon, authenticated using (true);
-- Writes (insert / update) are done by the app with the same key it already uses for hunts.
drop policy if exists pressure_hourly_write on public.pressure_hourly;
create policy pressure_hourly_write on public.pressure_hourly
  for all to anon, authenticated using (true) with check (true);
