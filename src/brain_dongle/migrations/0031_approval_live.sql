alter table approval_projects add column live_since timestamptz;

-- A changed remote starts fresh trust. Clear live mode in the same update.
create or replace function renew_approval_project_trust() returns trigger language plpgsql as $$
begin
    if new.remote <> old.remote then
        new.trust_id := gen_random_uuid();
        new.trusted_at := clock_timestamp();
        new.live_since := null;
    end if;
    return new;
end
$$;
