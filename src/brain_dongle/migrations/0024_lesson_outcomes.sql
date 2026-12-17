-- Historical serves have no snapshot. Their lesson may have changed since it was served.
alter table serve_lessons add column lesson_snapshot jsonb;

create table lesson_outcomes (
    id bigint generated always as identity primary key,
    serve_id bigint not null,
    lesson_id bigint not null,
    episode_id bigint references episodes on delete cascade,
    applicability text not null check (applicability in ('applicable', 'no_opportunity', 'unknown')),
    outcome text check (outcome in ('followed', 'missed', 'corrected', 'overridden', 'unknown')),
    supporting_episode_ids bigint[] not null default '{}',
    awaiting_evidence boolean not null default false,
    evaluated_at timestamptz not null default now(),
    foreign key (serve_id, lesson_id) references serve_lessons on delete cascade,
    unique nulls not distinct (serve_id, lesson_id, episode_id),
    check ((applicability = 'applicable') = (outcome is not null))
);

create index lesson_outcomes_opportunity_idx on lesson_outcomes (lesson_id, episode_id);
