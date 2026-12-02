create table pull_attempts (
    id          bigserial primary key,
    host        text not null,
    started_at  timestamptz not null,
    finished_at timestamptz,
    status      text not null check (status in ('running', 'ok', 'failed', 'unreachable')),
    error       text
);

create index pull_attempts_host_id on pull_attempts (host, id);
