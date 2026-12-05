-- M3 (DR-11): a bad model reply is about one episode. Record it; after two, dream and score skip the episode.

create table reflect_failures (
    episode_id     bigint not null references episodes (id) on delete cascade,
    model          text not null,
    prompt_version text not null,
    attempts       int not null,
    last_error     text not null,
    last_failed_at timestamptz not null default now(),
    primary key (episode_id, model, prompt_version)
);

alter table dream_runs add column episodes_failed int not null default 0;
alter table reflector_scores add column errors int not null default 0;
