-- Native evidence IDs survive a rebuild of the parsed episodes.
create table decision_case_revisions (
    id bigint generated always as identity primary key,
    case_id bigint not null references decision_cases,
    evidence jsonb not null,
    evidence_through timestamptz not null,
    fingerprint text not null,
    created_at timestamptz not null default now(),
    unique (case_id, fingerprint),
    unique (case_id, id)
);
create index on decision_case_revisions (case_id, evidence_through desc, id desc);

create trigger decision_case_revisions_append_only
    before update or delete on decision_case_revisions
    for each row execute function preserve_decision_label();

create table decision_extraction_scans (
    fingerprint text primary key,
    completed_at timestamptz not null default now()
);

alter table decision_labels
    add column case_revision_id bigint,
    add column verified_reply_id text,
    add column shareable boolean not null default false,
    add foreign key (case_id, case_revision_id) references decision_case_revisions (case_id, id),
    add check (case_revision_id is not null or (verified_reply_id is null and not shareable));

create or replace view current_decision_labels as
select l.* from decision_labels l
where not exists (select 1 from decision_labels next where next.prior_id = l.id);
