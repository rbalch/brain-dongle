-- Claims without an explicitly verified source are reservations only.
alter table console_coverage
    add column source jsonb,
    add column status text not null default 'unknown';

alter table console_review
    add column assignment uuid unique,
    add column state text not null default 'reserved',
    add column proposal uuid unique,
    add column draft text,
    add column post_id uuid unique,
    add column started bigint,
    add column receipt bigint;

-- Removal, expiry and a new head must retire any live decision on both screens.
create function close_review_proposal() returns trigger language plpgsql as $$
begin
    update console_request set state='closed', body=null
    where id=old.proposal and state='pending';
    return null;
end;
$$;

create trigger retire_proposal after delete or update of current_head,proposal on console_review
    for each row when (old.proposal is not null) execute function close_review_proposal();

-- An answer or follow-up must still require its review after coverage ends.
-- Do not use ON DELETE SET NULL, which would turn it into ordinary work.
alter table console_request add column review_assignment uuid;

-- Retain opaque IDs until box expiry to reject duplicate reviews and late prompts.
create table console_review_claim (
    fingerprint text primary key,
    assignment uuid unique not null,
    box bigint not null references console_box on delete cascade,
    expires timestamptz not null
);
