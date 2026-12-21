create table practice_prompts (
    id bigint generated always as identity primary key,
    parent_id bigint references practice_prompts(id),
    instruction text not null check (length(trim(instruction)) > 0),
    content_hash text not null unique,
    created_at timestamptz not null default now()
);

create function preserve_practice_prompt() returns trigger language plpgsql as $$
begin
    raise exception 'practice prompts are immutable';
end;
$$;

create trigger practice_prompts_immutable before update or delete on practice_prompts
for each row execute function preserve_practice_prompt();

create table practice_predictions (
    id bigint generated always as identity primary key,
    case_id text not null references practice_cases(id),
    fingerprint text not null,
    model text not null,
    prompt_id bigint not null references practice_prompts(id),
    probability_allow double precision check (probability_allow between 0 and 1),
    result text not null check (result in ('allow', 'ask', 'abstain', 'error')),
    latency_ms double precision not null,
    created_at timestamptz not null default now()
);

alter table practice_tag_state add column prompt_id bigint references practice_prompts(id);
