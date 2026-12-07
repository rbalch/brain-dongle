-- M4: a log of every set of lessons handed to a session, and which lessons were in it.

create table serves (
    id                bigint generated always as identity primary key,
    at                timestamptz not null default now(),
    tool              text not null check (tool in ('claude', 'codex', 'pi', 'cli', 'mcp')),
    via               text not null check (via in ('prime', 'mcp')),
    source_session_id text,
    host              text,
    cwd               text not null,
    repo              text
);

create index serves_at_idx on serves (at);
create index serves_source_session_id_idx on serves (source_session_id);

create table serve_lessons (
    serve_id  bigint not null references serves on delete cascade,
    lesson_id bigint not null references lessons on delete cascade,
    position  int not null,
    primary key (serve_id, lesson_id)
);
