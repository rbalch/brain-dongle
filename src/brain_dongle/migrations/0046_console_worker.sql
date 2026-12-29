-- A recent completed poll on the same live Socket Mode session.
create table console_worker (
    workspace text not null,
    channel text not null,
    owner text not null,
    instance uuid not null,
    checked timestamptz not null,
    primary key (workspace,channel,owner)
);
