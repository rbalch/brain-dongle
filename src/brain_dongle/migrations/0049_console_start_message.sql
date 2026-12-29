-- An explicit Slack start is valid for one minute. Never store its text.
create table console_start_message (
    box bigint not null references console_box on delete cascade,
    stamp text not null,
    expires timestamptz not null,
    primary key (box,stamp)
);
