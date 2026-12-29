-- One approved reviewer per provider repository, even across checkouts.
create table console_coverage (
    id bigint generated always as identity primary key,
    box bigint not null references console_box on delete cascade,
    company text not null,
    target jsonb not null,
    provider text not null,
    account text not null,
    repo text not null,
    existing boolean not null,
    expires timestamptz not null,
    paused boolean not null default false
);
create unique index console_coverage_scope on console_coverage(company,provider,repo);

create table console_review (
    coverage bigint not null references console_coverage on delete cascade,
    pr bigint not null,
    head text not null,
    claimed timestamptz not null,
    current_head boolean not null default true,
    primary key (coverage,pr,head)
);

-- Preserve duplicate notifications as evidence, without granting another review.
create table console_review_event (
    coverage bigint not null,
    event text not null,
    pr bigint not null,
    head text not null,
    observed timestamptz not null,
    primary key (coverage,event),
    foreign key (coverage,pr,head) references console_review on delete cascade
);
