create table decision_events (
    id bigint generated always as identity primary key,
    host text not null, kind text not null, source_id text not null,
    snapshot jsonb not null, fingerprint text not null,
    created_at timestamptz not null default now(),
    unique(host, kind, source_id)
);
create table decision_cases (
    id bigint generated always as identity primary key,
    event_id bigint not null unique references decision_events(id),
    kind text not null, evidence jsonb, created_at timestamptz not null default now()
);
create table decision_policies (
    id bigint generated always as identity primary key,
    version text not null unique, questions jsonb not null
);
create table decision_predictions (
    id bigint generated always as identity primary key,
    case_id bigint not null unique references decision_cases(id),
    policy_id bigint references decision_policies(id), model text, questions jsonb,
    probabilities jsonb, latency_ms double precision, route text not null, error text,
    created_at timestamptz not null default now()
);
