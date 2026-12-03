-- M2: episodes, each real message of Ryan's up to his next one, built from records.

create table episodes (
    id              bigint generated always as identity primary key,
    session_id      bigint not null references sessions on delete cascade,
    ask_turn_id     bigint not null unique references turns on delete cascade,
    seq             int not null,          -- 1-based order of the episode within its session
    prev_episode_id bigint references episodes on delete set null,
    ask_text        text not null,
    final_text      text,
    first_seq       int not null,          -- turns.seq of the ask
    last_seq        int not null,          -- turns.seq of the episode's last turn
    started_at      timestamptz,
    ended_at        timestamptz,
    project         text,
    turns           int not null,
    tool_calls      int not null,
    corrections     int not null,
    built_at        timestamptz not null default now()
);
create index on episodes (session_id, seq);
create index on episodes (started_at);

create table episode_subagents (
    session_id bigint primary key references sessions on delete cascade,
    episode_id bigint not null references episodes on delete cascade
);

create table episode_builds (
    session_id  bigint primary key references sessions on delete cascade,
    fingerprint text not null,
    built_at    timestamptz not null default now()
);
