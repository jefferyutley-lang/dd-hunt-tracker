-- Season history: daily club harvest totals for past seasons (DD Hunt Tracker).
-- NOT applied yet. Apply to Supabase project fkkmjfzjhoigqwimmdcq only after Jeff approves the preview.
--
-- Why a separate table: 2025-26 was kept as daily club totals only (no locations, no hunters).
-- Keeping it out of public.hunts keeps it out of Hunt # numbering, push notifications, the hunt
-- log and per-hunt stats.
--
-- One row per season + date. ducks / geese are the club's daily totals. youth = youth season day,
-- corp = day marked "Corp" in the note (likely a corporate hunt day). note keeps other remarks
-- ("WE DID IT" on 2026-01-22).
-- Weather is the farm's weather for that date from the same sources the app's Auto Weather uses:
-- Open-Meteo historical archive (daily max wind mph + dominant direction, high/low F, precipitation
-- in inches) and the New Madrid USGS gauge 07024175 (average gage height for the club-local day).
-- Source: Jeff's "25-26 Duck Numbers" note. Safe to re-run (seed rows are upserted).

create table if not exists public.season_daily_harvest (
  id bigint generated always as identity primary key,
  season text not null,
  harvest_date date not null,
  ducks integer not null default 0 check (ducks >= 0),
  geese integer not null default 0 check (geese >= 0),
  geese_species text,
  youth boolean not null default false,
  corp boolean not null default false,
  note text not null default '',
  wind text,
  wind_mph numeric,
  wind_dir text,
  high_temp integer,
  low_temp integer,
  river_level text,
  river_ft numeric,
  rainfall numeric,
  source text,
  created_at timestamptz not null default now(),
  unique (season, harvest_date)
);

-- Read-only for the app: history is loaded by migration, not edited from the app.
grant select on public.season_daily_harvest to anon, authenticated;
grant all on public.season_daily_harvest to service_role;
alter table public.season_daily_harvest enable row level security;
drop policy if exists season_daily_harvest_select on public.season_daily_harvest;
create policy season_daily_harvest_select on public.season_daily_harvest
  for select to anon, authenticated using (true);

insert into public.season_daily_harvest
  (season, harvest_date, ducks, geese, geese_species, youth, corp, note, wind, wind_mph, wind_dir,
   high_temp, low_temp, river_level, river_ft, rainfall, source)
values
  ('2025-26', '2025-11-22', 16, 0, null, true, false, '', '10 mph N', 10, 'N', 61, 46, '2.9 ft', 2.94, 0.04, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-11-23', 30, 0, null, true, false, '', '5 mph NNE', 5, 'NNE', 56, 43, '3.2 ft', 3.25, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-11-28', 18, 0, null, false, false, '', '7 mph NE', 7, 'NE', 42, 28, '4.0 ft', 3.96, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-11-29', 29, 0, null, false, false, '', '16 mph SSE', 16, 'SSE', 48, 35, '3.7 ft', 3.73, 0.12, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-11-30', 46, 0, null, false, false, '', '15 mph NNW', 15, 'NNW', 47, 28, '3.5 ft', 3.54, 0.01, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-07', 32, 0, null, false, false, '', '14 mph N', 14, 'N', 46, 35, '0.2 ft', 0.2, 0.04, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-08', 36, 1, 'snow', false, false, '', '12 mph N', 12, 'N', 38, 29, '0.7 ft', 0.74, 0.01, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-11', 11, 0, null, false, true, '', '8 mph S', 8, 'S', 46, 27, '-1.4 ft', -1.45, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-12', 13, 0, null, false, true, '', '10 mph N', 10, 'N', 48, 33, '-2.6 ft', -2.59, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-13', 12, 0, null, false, false, '', '16 mph NNE', 16, 'NNE', 42, 20, '-3.4 ft', -3.35, 0.01, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-14', 10, 0, null, false, false, '', '15 mph N', 15, 'N', 23, 13, '-3.1 ft', -3.08, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-16', 15, 0, null, false, false, '', '14 mph SSW', 14, 'SSW', 48, 30, '-1.1 ft', -1.12, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-17', 10, 0, null, false, false, '', '13 mph SSW', 13, 'SSW', 57, 41, '-2.1 ft', -2.1, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-18', 30, 0, null, false, false, '', '22 mph SSW', 22, 'SSW', 60, 36, '-3.1 ft', -3.08, 0.56, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-19', 17, 0, null, false, false, '', '16 mph W', 16, 'W', 43, 29, '-3.0 ft', -2.98, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-20', 14, 0, null, false, false, '', '14 mph SSW', 14, 'SSW', 59, 33, '-3.0 ft', -2.95, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-21', 9, 0, null, false, false, '', '14 mph NE', 14, 'NE', 50, 36, '1.2 ft', 1.25, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-27', 6, 0, null, false, false, '', '12 mph S', 12, 'S', 67, 53, '2.8 ft', 2.83, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-28', 17, 0, null, false, false, '', '24 mph SW', 24, 'SW', 72, 37, '1.2 ft', 1.19, 0.26, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-29', 82, 0, null, false, false, '', '19 mph NW', 19, 'NW', 37, 23, '0.4 ft', 0.41, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-30', 11, 2, 'snow', false, false, '', '9 mph WNW', 9, 'WNW', 35, 21, '1.1 ft', 1.07, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2025-12-31', 6, 0, null, false, false, '', '8 mph WSW', 8, 'WSW', 48, 28, '2.7 ft', 2.67, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-01', 3, 0, null, false, false, '', '4 mph WNW', 4, 'WNW', 54, 33, '3.3 ft', 3.32, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-02', 3, 0, null, false, false, '', '10 mph NE', 10, 'NE', 41, 33, '3.1 ft', 3.13, 0.01, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-03', 17, 0, null, false, false, '', '10 mph N', 10, 'N', 42, 30, '2.9 ft', 2.89, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-08', 18, 0, null, false, false, '', '21 mph S', 21, 'S', 69, 50, '-0.0 ft', -0.04, 0.06, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-09', 21, 2, 'specks', false, false, '', '20 mph NW', 20, 'NW', 64, 50, '-1.1 ft', -1.08, 0.24, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-10', 37, 0, null, false, false, '', '16 mph NW', 16, 'NW', 53, 40, '0.0 ft', 0.03, 0.01, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-11', 7, 0, null, false, false, '', '15 mph NW', 15, 'NW', 41, 30, '1.8 ft', 1.78, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-12', 6, 0, null, false, false, '', '11 mph SSW', 11, 'SSW', 51, 28, '2.5 ft', 2.48, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-15', 18, 0, null, false, true, '', '9 mph WNW', 9, 'WNW', 34, 22, '4.2 ft', 4.15, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-16', 26, 0, null, false, true, '', '12 mph SW', 12, 'SW', 48, 33, '4.6 ft', 4.6, 0.02, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-17', 27, 0, null, false, false, '', '16 mph WNW', 16, 'WNW', 37, 20, '5.2 ft', 5.22, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-18', 9, 0, null, false, false, '', '12 mph WSW', 12, 'WSW', 31, 15, '5.3 ft', 5.26, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-21', 46, 0, null, false, false, '', '13 mph SSW', 13, 'SSW', 48, 33, '4.8 ft', 4.82, 0.4, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-22', 44, 0, null, false, false, 'WE DID IT', '9 mph NNE', 9, 'NNE', 44, 29, '3.3 ft', 3.29, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-23', 38, 0, null, false, false, '', '17 mph NNE', 17, 'NNE', 30, 13, '0.7 ft', 0.7, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-30', 2, 0, null, false, false, '', '14 mph N', 14, 'N', 20, 11, '6.2 ft', 6.15, 0.0, 'Jeff''s 2025-26 duck numbers note'),
  ('2025-26', '2026-01-31', 2, 0, null, false, false, '', '14 mph NNW', 14, 'NNW', 19, 11, '6.7 ft', 6.72, 0.0, 'Jeff''s 2025-26 duck numbers note')
on conflict (season, harvest_date) do update set
  ducks = excluded.ducks, geese = excluded.geese, geese_species = excluded.geese_species,
  youth = excluded.youth, corp = excluded.corp, note = excluded.note, wind = excluded.wind,
  wind_mph = excluded.wind_mph, wind_dir = excluded.wind_dir, high_temp = excluded.high_temp,
  low_temp = excluded.low_temp, river_level = excluded.river_level, river_ft = excluded.river_ft,
  rainfall = excluded.rainfall, source = excluded.source;
