-- M1: raw store, landing bookkeeping, parsed records, and the corrections view.

create table raw_files (
    sha256       text primary key,
    size         bigint not null,
    archive_path text not null,
    first_seen   timestamptz not null default now()
);

create table file_versions (
    id          bigint generated always as identity primary key,
    host        text not null,
    source      text not null,
    rel_path    text not null,
    sha256      text not null references raw_files,
    seen_at     timestamptz not null default now(),
    parsed_at   timestamptz,
    parse_error text,
    unique (host, source, rel_path, sha256)
);

create table ships (
    host            text not null,
    shipped_at      timestamptz not null,
    shipper_version text,
    sources         jsonb not null,
    primary key (host, shipped_at)
);

create table ingest_runs (
    id           bigint generated always as identity primary key,
    started_at   timestamptz not null default now(),
    finished_at  timestamptz,
    status       text not null check (status in ('running', 'ok', 'failed')),
    files_landed int not null default 0,
    files_parsed int not null default 0,
    parse_errors int not null default 0,
    error        text
);

create table alerts (
    id        bigint generated always as identity primary key,
    sent_at   timestamptz not null default now(),
    kind      text not null,
    host      text,
    message   text not null,
    delivered boolean not null
);

create table sessions (
    id                bigint generated always as identity primary key,
    source            text not null,
    source_session_id text not null,
    host              text not null,
    parent_session_id bigint references sessions on delete set null,
    cwd               text,
    git_branch        text,
    model             text,
    title             text,
    started_at        timestamptz,
    ended_at          timestamptz,
    file_version_id   bigint not null references file_versions,
    meta              jsonb,
    unique (source, source_session_id)
);

create table turns (
    id                    bigint generated always as identity primary key,
    session_id            bigint not null references sessions on delete cascade,
    source                text not null,
    source_turn_id        text not null,
    parent_source_turn_id text,
    seq                   int not null,
    role                  text not null check (role in ('user', 'assistant', 'system')),
    ts                    timestamptz,
    text                  text,
    interrupted           boolean not null default false,
    model                 text,
    file_version_id       bigint not null references file_versions,
    line                  int,
    raw                   jsonb,
    unique (source, source_turn_id)
);

create table tool_calls (
    id              bigint generated always as identity primary key,
    turn_id         bigint not null references turns on delete cascade,
    source          text not null,
    source_call_id  text not null,
    name            text not null,
    input           jsonb,
    output          text,
    is_error        boolean,
    outcome         text not null default 'unknown'
                    check (outcome in ('ok', 'error', 'denied', 'interrupted', 'unknown')),
    denied_by       text check (denied_by in ('user', 'policy')),
    ts              timestamptz,
    file_version_id bigint not null references file_versions,
    line            int,
    unique (source, source_call_id)
);

create table shell_commands (
    id                bigint generated always as identity primary key,
    host              text not null,
    source_command_id text not null,
    ts                timestamptz not null,
    duration_ms       bigint,
    exit_code         int,
    command           text not null,
    cwd               text,
    shell_session     text,
    hostname          text,
    deleted_at        timestamptz,
    file_version_id   bigint not null references file_versions,
    unique (host, source_command_id)
);

create view corrections as
select 'denied_call'::text as kind, c.source, t.session_id, c.turn_id, c.id as tool_call_id, c.ts, c.denied_by
from tool_calls c
join turns t on t.id = c.turn_id
where c.outcome = 'denied'
union all
select 'interrupted_call', c.source, t.session_id, c.turn_id, c.id, c.ts, c.denied_by
from tool_calls c
join turns t on t.id = c.turn_id
where c.outcome = 'interrupted'
union all
select 'interrupted_turn', t.source, t.session_id, t.id, null::bigint, t.ts, null::text
from turns t
where t.interrupted;
