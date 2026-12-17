-- Keep decision-time inputs across nights. Results and labels use the decision store.
create table decision_advice_inputs (
    id bigint generated always as identity primary key,
    fingerprint text not null unique,
    policy_id bigint not null references decision_policies(id),
    model text not null,
    episode_id bigint not null,
    judge_key text,
    verdict text check (verdict in ('shown', 'rejected')),
    judge_model text,
    snapshot jsonb not null,
    completed_at timestamptz
);

create index decision_advice_pending on decision_advice_inputs (policy_id, model, id) where completed_at is null;
create index decision_advice_judge on decision_advice_inputs (judge_key) where verdict is null;
