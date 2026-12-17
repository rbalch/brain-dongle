create table approval_hosts (
    host text primary key,
    credential_hash text not null unique,
    enrolled_at timestamptz not null default clock_timestamp()
);

create table approval_projects (
    host text not null references approval_hosts(host) on delete cascade,
    common_dir text not null,
    remote text not null,
    observe boolean not null default false,
    primary key (host, common_dir)
);

create index decision_events_approval_host_recent
    on decision_events (host, id desc) where kind = 'approval';
