-- Screen scores do not participate in the approval policy's replay or activation history.
create table decision_screen_scores (
    id bigint generated always as identity primary key,
    cohort_id bigint not null references decision_cohorts(id),
    policy_id bigint not null references decision_policies(id),
    provider text not null check (provider in ('inkling', 'systemone')),
    model text not null,
    questions jsonb not null,
    valid_count integer not null check (valid_count >= 0),
    created_at timestamptz not null default now()
);

-- A null score records a confirmed disable. An enable points at the specific score it used.
create table decision_screen_activations (
    id bigint generated always as identity primary key,
    score_id bigint references decision_screen_scores(id),
    created_at timestamptz not null default now()
);

-- This is ordinary dream progress with a separate model prediction for its provenance.
create table decision_screen_skips (
    episode_id bigint not null references episodes(id) on delete cascade,
    dream_model text not null,
    dream_prompt_version text not null,
    prediction_id bigint not null unique references decision_predictions(id),
    primary key (episode_id, dream_model, dream_prompt_version)
);
