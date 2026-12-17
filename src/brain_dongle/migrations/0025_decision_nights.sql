create table decision_nights (
    run_id bigint not null references dream_runs on delete cascade,
    stage text not null check (stage in ('extraction', 'advice', 'opportunities', 'audit')),
    processed integer not null default 0 check (processed >= 0),
    changed integer not null default 0 check (changed >= 0),
    errors integer not null default 0 check (errors >= 0),
    skip_reason text,
    finished_at timestamptz,
    primary key (run_id, stage)
);

-- Rebuilds replace episode IDs. Keep evaluations keyed by their source evidence.
create table decision_night_opportunities (
    fingerprint text primary key,
    applicability text not null check (applicability in ('applicable', 'no_opportunity', 'unknown')),
    outcome text check (outcome in ('followed', 'missed', 'corrected', 'overridden', 'unknown')),
    supports_ask boolean not null,
    supports_next boolean not null,
    check ((applicability = 'applicable') = (outcome is not null))
);

create table decision_policy_suggestions (
    fingerprint text primary key,
    case_ids bigint[] not null,
    suggestion text not null
);

-- One stable sample for the current pool of unreviewed, confident grants.
create table decision_night_audit (
    singleton boolean primary key default true check (singleton),
    pool bigint[] not null,
    sample bigint[] not null
);
