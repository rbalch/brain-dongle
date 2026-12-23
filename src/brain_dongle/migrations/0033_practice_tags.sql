create table practice_tags (
    id bigint generated always as identity primary key,
    case_id text not null references practice_cases(id),
    revision integer not null check (revision > 0),
    answer text check (answer in ('allow', 'ask')),
    reason text,
    batch_id uuid,
    reverses integer,
    created_at timestamptz not null default now(),
    unique (case_id, revision),
    unique (case_id, reverses),
    foreign key (case_id, reverses) references practice_tags (case_id, revision),
    check (reverses is null or reverses < revision),
    check (answer is not null or (reverses is not null and reason is null))
);

create function preserve_practice_tag() returns trigger language plpgsql as $$
begin
    raise exception 'practice tags are append-only';
end;
$$;

create trigger practice_tags_append_only before update or delete on practice_tags
for each row execute function preserve_practice_tag();

create table practice_tag_state (
    singleton boolean primary key default true check (singleton),
    batch_id uuid not null,
    case_ids text[] not null,
    position integer not null check (position between 0 and cardinality(case_ids)),
    generation bigint not null default 0,
    skipped text[] not null default '{}',
    check (skipped <@ case_ids)
);
