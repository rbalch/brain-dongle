create table training_sets (
    id bigint generated always as identity primary key,
    domain text not null check (domain = 'code'),
    cutoff timestamptz not null,
    manifest_hash text not null unique,
    manifest jsonb not null,
    created_at timestamptz not null default now()
);

create table training_examples (
    set_id bigint not null references training_sets,
    case_id bigint not null references decision_cases,
    label_id bigint not null references decision_labels,
    -- Decision case revisions arrive in 0029. The exporter checks the case and revision together.
    case_revision_id bigint not null,
    split text not null check (split in ('train', 'validation', 'test')),
    group_id text not null,
    case_time timestamptz not null,
    source_ids text[] not null,
    label text not null,
    verified_reply_id text,
    content_hash text not null,
    primary key (set_id, case_id)
);

create index on training_examples (set_id, split, case_time, case_id);
