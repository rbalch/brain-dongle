-- Console data never joins collector hosts, transcripts or training records.
-- Owner grants are immutable. Replacing a grant drops its dependent content.
create table console_watch (
    id bigint generated always as identity primary key,
    company text not null,
    settings jsonb not null unique,
    expires timestamptz not null,
    state text not null default 'active',
    generation bigint not null default 1,
    due timestamptz not null,
    last_success timestamptz,
    status text not null default 'unknown',
    roster jsonb not null default '{}'
);

create table console_item (
    id bigint generated always as identity primary key,
    watch bigint not null references console_watch on delete cascade,
    kind text not null,
    revision integer not null,
    state text not null,
    notified integer not null default 0,
    root text,
    prompt text,
    unique(watch,kind)
);

create table console_revision (
    item bigint not null references console_item on delete cascade,
    revision integer not null,
    evidence jsonb not null,
    draft text,
    created timestamptz not null,
    primary key(item,revision)
);

create table console_decision (
    item bigint not null,
    revision integer not null,
    actor text not null,
    action text not null,
    decided timestamptz not null,
    foreign key(item,revision) references console_revision on delete cascade
);

-- Keep only an opaque receipt after the grant expires.
create table console_attempt (
    request_id uuid primary key,
    item bigint not null,
    revision integer not null,
    started timestamptz not null,
    outcome text not null default 'unknown',
    unique(item,revision)
);
