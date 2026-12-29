-- A box grants discovery independently of any watch or client session.
create table console_box (
    id bigint generated always as identity primary key,
    company text not null,
    target jsonb not null,
    policy jsonb not null,
    personal jsonb not null,
    expires timestamptz not null,
    state text not null default 'active',
    generation bigint not null default 0,
    due timestamptz not null,
    last_success timestamptz,
    status text not null default 'unknown',
    reason text,
    roster jsonb not null default '[]',
    layout jsonb not null default '{}'
);
