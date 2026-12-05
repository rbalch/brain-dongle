-- M3: one row per `bdongle label score` run, so a change of prompt or model is judged against the last score.

create table reflector_scores (
    id               bigint generated always as identity primary key,
    at               timestamptz not null default now(),
    model            text not null,
    prompt_version   text not null,
    labeled          int not null,
    tp int not null, fp int not null, fn int not null, tn int not null,
    lessons_compared int not null,   -- tp pairs whose similarity was computed (0 without an embedder)
    lessons_matched  int not null,
    mean_similarity  real,
    kind_right       int not null
);
