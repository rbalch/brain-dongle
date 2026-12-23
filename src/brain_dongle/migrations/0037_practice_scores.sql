create table practice_score_runs (
    id bigint generated always as identity primary key,
    snapshot jsonb not null,
    created_at timestamptz not null default now()
);

-- A missing row means the score stopped before this case finished.
create table practice_score_results (
    run_id bigint not null references practice_score_runs(id),
    case_id text not null,
    result text not null check (result in ('allow','ask','abstain','error','conflict','missing','unsupported')),
    probability_allow double precision check (probability_allow between 0 and 1),
    latency_ms double precision,
    primary key (run_id, case_id)
);

create function preserve_practice_score() returns trigger language plpgsql as $$
begin
    raise exception 'practice scores are immutable';
end;
$$;

create trigger practice_score_runs_immutable before update or delete on practice_score_runs
for each row execute function preserve_practice_score();

create trigger practice_score_results_immutable before update or delete on practice_score_results
for each row execute function preserve_practice_score();
