-- Dog retrieves per hunt (DD Hunt Tracker).
-- NOT applied yet. Run once in the Supabase SQL editor (project fkkmjfzjhoigqwimmdcq) after Jeff approves.
--
-- Shape: a JSON object of dog name -> number of retrieves, e.g. {"Cheeka": 4, "Dolly": 2}.
--   * a dog that is present in the object was on the hunt (0 retrieves is valid)
--   * a dog that is missing was not on the hunt
--   * NULL = no dogs on the hunt (every existing row stays NULL)
-- The dog list itself lives in dog_retrieves.py (CLUB_DOGS), so adding a dog later needs no schema change.
-- Safe to re-run.

alter table public.hunts
  add column if not exists dog_retrieves jsonb;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'hunts_dog_retrieves_is_object' and conrelid = 'public.hunts'::regclass
  ) then
    alter table public.hunts
      add constraint hunts_dog_retrieves_is_object
      check (dog_retrieves is null or jsonb_typeof(dog_retrieves) = 'object');
  end if;
end $$;

comment on column public.hunts.dog_retrieves is
  'Dog name -> retrieves on this hunt, e.g. {"Cheeka": 4, "Dolly": 2}. NULL = no dogs on the hunt.';
