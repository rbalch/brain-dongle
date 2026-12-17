-- Keep the verified target as seen at permission delivery. Replaying clicks
-- must not move votes when a PR changes base or disappears from GitHub.
create table approval_github_scopes (
    trust_id uuid not null,
    permission_id text not null,
    action text[] not null,
    pr_number integer not null check (pr_number > 0),
    head text not null check (head ~ '^[0-9a-f]{40}$'),
    primary key (trust_id, permission_id)
);
