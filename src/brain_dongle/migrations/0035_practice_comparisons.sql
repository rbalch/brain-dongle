create table practice_comparisons (
    id bigint generated always as identity primary key,
    snapshot jsonb not null,
    created_at timestamptz not null default now()
);

create function preserve_practice_comparison() returns trigger language plpgsql as $$
begin
    raise exception 'practice comparisons are immutable';
end;
$$;

create trigger practice_comparisons_immutable before update or delete on practice_comparisons
for each row execute function preserve_practice_comparison();
