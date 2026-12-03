-- M3: the reflector's result for one episode, keyed by model and prompt version.

create table reflections (
    episode_id     bigint not null references episodes on delete cascade,
    model          text not null,
    prompt_version text not null,
    signal         text not null check (signal in ('none', 'pushback', 'remember', 'flagged')),
    is_correction  boolean not null,
    lesson         text,
    kind           text check (kind in ('fact', 'decision', 'preference', 'behavior', 'workflow')),
    scope_type     text check (scope_type in ('repo', 'org', 'language', 'global')),
    scope_value    text,
    why            text,
    created_at     timestamptz not null default now(),
    primary key (episode_id, model, prompt_version),
    check (is_correction = (lesson is not null)),
    check ((lesson is null) = (kind is null) and (lesson is null) = (scope_type is null))
);
