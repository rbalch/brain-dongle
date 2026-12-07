-- M4: "remember this" saves from agents, queued here until the nightly dream files them as candidate lessons.

create table remembered (
    id          bigint generated always as identity primary key,
    at          timestamptz not null default now(),
    text        text not null,
    scope_type  text check (scope_type in ('repo', 'org', 'language', 'global')),
    scope_value text,
    tool        text,
    host        text,
    cwd         text,
    repo        text,
    filed_at    timestamptz,
    lesson_id   bigint references lessons on delete set null,
    error       text
);
