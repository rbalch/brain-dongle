create table decision_labels (
    id bigint generated always as identity primary key,
    case_id bigint not null references decision_cases(id),
    source text not null check (source in ('review', 'human_click', 'inferred')),
    answer text not null check (answer <> ''),
    reason text,
    created_at timestamptz not null default now(),
    prior_id bigint unique,
    unique (case_id, source, id),
    foreign key (case_id, source, prior_id) references decision_labels (case_id, source, id),
    check (prior_id < id)
);

create unique index decision_labels_one_root
    on decision_labels (case_id, source) where prior_id is null;

create view current_decision_labels as
select l.* from decision_labels l
where not exists (select 1 from decision_labels next where next.prior_id = l.id);

create function preserve_decision_label() returns trigger language plpgsql as $$
begin
    raise exception 'decision labels are append-only';
end;
$$;

create trigger decision_labels_append_only
    before update or delete on decision_labels
    for each row execute function preserve_decision_label();

create table decision_review_state (
    singleton boolean primary key default true check (singleton),
    review_id uuid not null,
    case_ids bigint[] not null,
    next_case_id bigint references decision_cases(id),
    check (next_case_id is null or next_case_id = any(case_ids))
);
