-- M3: the gold set. A fixed stratified sample of episodes and Ryan's labels for them.
-- No foreign key to episodes: labels survive an episode rebuild.

create table gold_sample (
    episode_id bigint primary key,
    stratum    text not null check (stratum in ('corrected', 'pushback', 'random')),
    position   int not null,
    drawn_at   timestamptz not null default now()
);

create table gold_labels (
    episode_id    bigint primary key,
    is_correction boolean not null,
    lesson        text,
    kind          text check (kind in ('fact', 'decision', 'preference', 'behavior', 'workflow')),
    labeled_at    timestamptz not null default now(),
    check ((is_correction and lesson is not null and kind is not null)
           or (not is_correction and lesson is null and kind is null))
);
