-- A resolved request keeps only routing information for replay protection.
create table console_request (
    id uuid primary key,
    box bigint not null references console_box on delete cascade,
    job bigint references console_job on delete cascade,
    target jsonb not null,
    kind text not null,
    revision integer not null,
    body jsonb,
    created timestamptz not null,
    expires timestamptz not null,
    state text not null default 'pending',
    prompt jsonb
);
create unique index console_client_request on console_request
    (box, (target->>'herdr_session'), (target->>'agent'), (target->>'session'), (target->>'question'),revision);
create unique index console_request_prompt on console_request
    ((prompt->>'workspace'), (prompt->>'channel'), (prompt->>'thread'));

create unique index console_open_question on console_request
    (box, (target->>'herdr_session'), (target->>'agent'), (target->>'session'), (target->>'question'))
    where state in ('pending','unknown');
