-- One pending request per job. Ownership changes only on an exact receipt.
create table console_job (
    id bigint generated always as identity primary key,
    company text not null,
    goal text not null,
    owner jsonb not null,
    grants bigint[] not null,
    revision bigint not null default 1,
    state text not null default 'open',
    pending jsonb,
    expires timestamptz not null,
    check ((state in ('pending','unknown')) = (pending is not null))
);

create table console_job_event (
    id bigint generated always as identity primary key,
    job bigint not null references console_job on delete cascade,
    kind text not null,
    source jsonb not null,
    body text not null,
    occurred timestamptz not null
);

-- A later handoff can quote earlier work. Purge the whole history when
-- any participating box loses its grant, including an intermediate owner.
create function forget_console_jobs() returns trigger language plpgsql as $$
begin
    delete from console_job where old.id = any(grants);
    return old;
end
$$;
create trigger forget_box_jobs before delete on console_box
    for each row execute function forget_console_jobs();
