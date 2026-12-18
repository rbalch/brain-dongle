create table practice_cases (
    id text primary key,
    origin text not null,
    host text not null,
    source text not null,
    native_session text not null,
    native_id text not null,
    evidence jsonb not null,
    fingerprint text not null,
    created_at timestamptz not null default now(),
    unique (origin, host, source, native_session, native_id)
);

create table practice_case_outcomes (
    case_id text not null references practice_cases(id),
    fingerprint text not null,
    evidence jsonb not null,
    primary key (case_id, fingerprint)
);
