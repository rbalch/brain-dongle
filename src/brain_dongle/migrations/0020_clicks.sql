create table approval_click_events (
    namespace text not null,
    host text not null,
    kind text not null check (kind in ('pre_tool_use', 'permission_request', 'tool_decision')),
    event_id text not null,
    occurred_at timestamptz not null,
    received_at timestamptz not null default clock_timestamp(),
    payload jsonb not null,
    source_proven boolean not null default false,
    deliveries bigint not null default 1,
    conflicted boolean not null default false,
    primary key (namespace, host, kind, event_id)
);

create index approval_click_events_order on approval_click_events
    (namespace, host, occurred_at, kind, event_id);
