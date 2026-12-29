-- Launch grants are separate from discovery and client access.
create table console_launch (
    box bigint primary key references console_box on delete cascade,
    client text,
    folder text,
    boot boolean not null default false,
    overrides jsonb not null default '{}'
);

-- Keep a fingerprint for retries. The goal travels only to the checked client.
create table console_start (
    id uuid primary key,
    box bigint not null references console_box on delete cascade,
    sequence bigint generated always as identity,
    fingerprint text not null,
    plan jsonb not null
);

create function forget_console_launch() returns trigger language plpgsql as $$
begin
    if not coalesce((new.policy->>'connected')::boolean, false) then
        delete from console_launch where box=new.id;
    end if;
    return new;
end
$$;
create trigger disconnect_launch after update of policy on console_box
    for each row execute function forget_console_launch();
