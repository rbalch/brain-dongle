-- M3: one row per `bdongle dream` run, for status and the morning recap.

create table dream_runs (
    id                 bigint generated always as identity primary key,
    started_at         timestamptz not null default now(),
    finished_at        timestamptz,
    status             text not null check (status in ('running', 'ok', 'stopped', 'failed')),
    model              text not null,
    prompt_version     text not null,
    reflected          int not null default 0,
    corrections        int not null default 0,
    lessons_new        int not null default 0,
    lessons_reinforced int not null default 0,
    error              text,
    lessons_narrowed   int not null default 0,
    lessons_replaced   int not null default 0,
    recapped_at        timestamptz          -- set by DR-07's recap
);
