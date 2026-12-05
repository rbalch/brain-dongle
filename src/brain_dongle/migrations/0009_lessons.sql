-- M3: lessons the reflector learns from corrections, with the evidence and history behind each.

create table lessons (
    id            bigint generated always as identity primary key,
    kind          text not null check (kind in ('fact', 'decision', 'preference', 'behavior', 'workflow')),
    rule          text not null,
    scope_type    text not null check (scope_type in ('repo', 'org', 'language', 'global')),
    scope_value   text,
    status        text not null check (status in ('candidate', 'live', 'killed', 'replaced')),
    human_edited  boolean not null default false,
    supersedes_id bigint references lessons on delete set null,
    embed_sha256  text,
    created_at    timestamptz not null default now(),
    updated_at    timestamptz not null default now()
);

create table lesson_evidence (
    lesson_id  bigint not null references lessons on delete cascade,
    episode_id bigint not null references episodes on delete cascade,
    stance     text not null check (stance in ('support', 'contradict')),
    created_at timestamptz not null default now(),
    primary key (lesson_id, episode_id)
);

create table lesson_events (
    id         bigint generated always as identity primary key,
    lesson_id  bigint not null references lessons on delete cascade,
    at         timestamptz not null default now(),
    action     text not null check (action in ('new', 'reinforce', 'narrow', 'replace', 'promote', 'edit', 'kill')),
    episode_id bigint references episodes on delete set null,
    detail     text
);
