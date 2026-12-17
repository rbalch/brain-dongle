alter table approval_projects
    add column trust_id uuid not null unique default gen_random_uuid(),
    add column trusted_at timestamptz not null default clock_timestamp();

create function renew_approval_project_trust() returns trigger language plpgsql as $$
begin
    if new.remote <> old.remote then
        new.trust_id := gen_random_uuid();
        new.trusted_at := clock_timestamp();
    end if;
    return new;
end
$$;

create trigger approval_project_remote_changed
before update of remote on approval_projects
for each row execute function renew_approval_project_trust();

-- Keep the identity snapshot and rule history when an enrollment or trust is removed.
create table approval_rules (
    id bigint generated always as identity primary key,
    trust_id uuid not null,
    host text not null,
    common_dir text not null,
    remote text not null,
    relative_cwd text not null,
    permission_class text not null check (permission_class = 'local-bash'),
    action text[] not null,
    worktrees text[] not null default '{}',
    status text not null check (status in ('candidate', 'eligible', 'suspended', 'revoked')),
    vote_ids text[] not null default '{}',
    vote_count integer generated always as (cardinality(vote_ids)) stored,
    grant_source text check (grant_source in ('learned', 'direct')),
    generation bigint not null default 0,
    reason text,
    evidence_id text,
    reset_at timestamptz not null,
    eligible_after timestamptz,
    created_at timestamptz not null default clock_timestamp(),
    changed_at timestamptz not null default clock_timestamp(),
    unique (trust_id, relative_cwd, action),
    check ((status = 'eligible') = (grant_source is not null)),
    check ((status = 'eligible') = (eligible_after is not null)),
    check (grant_source <> 'learned' or vote_count >= 3),
    check (grant_source <> 'direct' or vote_count = 0),
    check (status <> 'revoked' or vote_count = 0)
);

create index approval_rules_host on approval_rules (host);

create table approval_rule_history (
    id bigint generated always as identity primary key,
    rule_id bigint not null references approval_rules(id),
    status text not null,
    vote_ids text[] not null,
    grant_source text,
    generation bigint not null,
    worktrees text[] not null,
    reason text,
    evidence_id text,
    changed_at timestamptz not null
);

create index approval_rule_history_rule on approval_rule_history (rule_id, id);
