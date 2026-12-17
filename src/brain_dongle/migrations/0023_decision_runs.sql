alter table decision_policies
    add column draft jsonb,
    add column parent_id bigint references decision_policies(id);

create function preserve_decision_policy() returns trigger language plpgsql as $$
begin
    raise exception 'decision policy versions are immutable';
end;
$$;

create trigger decision_policies_immutable
    before update or delete on decision_policies
    for each row when (old.draft is not null)
    execute function preserve_decision_policy();

create table decision_cohorts (
    id bigint generated always as identity primary key,
    name text not null,
    kind text not null,
    created_at timestamptz not null default now(),
    cases jsonb not null
);

create index decision_cohorts_lookup on decision_cohorts (kind, name, id desc);

create table decision_runs (
    id bigint generated always as identity primary key,
    cohort_id bigint not null references decision_cohorts(id),
    policy_id bigint not null references decision_policies(id),
    model text not null,
    profile text not null check (profile in ('stock', 'policy', 'memory')),
    questions jsonb not null,
    started_at timestamptz not null default now(),
    completed_at timestamptz
);

create table decision_run_results (
    run_id bigint not null references decision_runs(id),
    case_id bigint not null references decision_cases(id),
    retrieval_ids bigint[] not null,
    probabilities jsonb,
    probability_yes double precision check (probability_yes between 0 and 1),
    latency_ms double precision not null,
    route text not null check (route in ('allow', 'ask', 'abstain')),
    error text,
    created_at timestamptz not null default now(),
    primary key (run_id, case_id),
    check (error is null or route = 'abstain')
);

create table decision_policy_activations (
    id bigint generated always as identity primary key,
    policy_id bigint not null references decision_policies(id),
    run_id bigint not null references decision_runs(id),
    action text not null check (action in ('activate', 'rollback')),
    created_at timestamptz not null default now()
);
