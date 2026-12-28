-- One best-effort report per run. Status and recap use the original final counters.
alter table dream_runs
    add column reported_at timestamptz,
    add column progress jsonb;
