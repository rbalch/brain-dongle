# Codex in brain-dongle

Start a fresh Codex session in a trusted checkout. Use these skills from the repo root.

| Invoke | Purpose |
| --- | --- |
| `$planner` | Prepare the spec and reviewed task drafts together for Ryan's review. |
| `$orchestrate tasks/<slug>` | Build a plan. Pass one task file to build just that task. Sections 9 and 10 handle Ryan’s PR feedback. |
| `$finding-triage` | Classify findings and count sightings. |
| `$ledger-ops` | Work on decisions, controls and generated views. |

Each entry in `.agents/skills/` reads the matching skill under `.claude/skills/`.
If a session lacks a shortcut, read `.agents/skills/<name>/SKILL.md` directly.
Use this guide and [Codex review](codex-review.md) for Codex only. Keep the
remaining shared steps, including live rules, triage, CI and human approvals.
Reading a skill to check its instructions does not start a run.

## Access and tools

The project requests Auto-review for eligible access requests, with the workspace
sandbox and restricted network. Session settings and managed policy take priority.
Report a denied command and what remains unchecked. Keep local overrides and
credentials out of git.

- For every question to Ryan, including any step that calls for `AskUserQuestion`,
  use Codex’s native `request_user_input` picker. Give two or three options per
  question and up to three questions per call. Follow `AGENTS.md` for wording.
  Wait for Ryan’s selection before starting work that depends on it.
- Use shell reads, `rg` and patches for file tools. Read ignored task files by
  explicit path. Keep each worker’s logs and scripts in its own `mktemp -d`
  directory. Poll long commands through exit and collect their status.
- For `Agent`, spawn the matching project role below. For `SendMessage`, message
  the active worker or resume the idle worker for fixes. Queue work to fit the
  session limit. Keep both task reviews.

## Planning and dispatch

### Keep an approved build moving

In Codex, these steps replace routine stops in the shared orchestrate skill’s
task review and fix loop. Apply the interruption guidance in `AGENTS.md`.

- Resolve routine task ambiguities from the spec, code and preferences. Record the
  decision in the brief and PR. Recheck the brief and continue. A worker asking
  for help sends the issue to the orchestrator, who decides whether Ryan needs to act.
- If a test has a mechanical fault, keep the original proof. Commit the correction
  alone and verify the corrected test against the pre-change code. Have the reviewer
  check both proofs. Preserve the acceptance criteria. A change to the agreed
  behavior still needs Ryan’s direction.
- Follow up on an incomplete worker report, retry failed checks and use the model
  escalation rules below. Keep independent work moving if one task needs Ryan.
  Report routine calls together at the end.
- When Ryan asks for PRs as work proceeds, open a draft landing from the epic
  once the first reviewed change merges and the epic passes its checks. Keep the
  draft current as work lands. Follow section 9 for premerges, live checks, readiness
  and Ryan’s merge. A draft does not freeze the epic.

### Planning and workers

Resolve design choices with Ryan before writing the final spec. Follow the
planner’s path `docs/specs/<slug>.md`. Use existing ADRs as the format if
`creating-adrs` is absent. Once Ryan agrees on the design, draft the spec and
all task files together. Keep the task files under `tasks/<slug>/` in the root
checkout. Run `make tasks PLAN=tasks/<slug>` and a plan-time task critic for
each brief before opening the spec PR. Give critics the actual spec worktree path.

Reconcile findings across the spec, task files, command examples and any ADR.
Recheck changed briefs and rerun the task listing. Give Ryan the task path and
the spec PR together so he can review both. Repeat this check when review
changes the plan. Wait for Ryan's approval and the spec PR merge before starting
the epic or dispatching builders.

| Shared role | Codex role | Checkout |
| --- | --- | --- |
| task-critic | `task-critic` | Root, read-only. Check the named epic ref at dispatch. |
| builder | `builder` | Fresh task branch, then the same worktree for fixes. |
| boundary-reviewer | `boundary-reviewer` | Separate detached worktree at the reviewed commit. |
| reviewer | `bd-reviewer` | Builder’s worktree while idle, or the assigned check-in worktree. |
| control-author | `control-author` | Assigned control branch and worktree. |

Use `bd-reviewer` to avoid a personal role named `reviewer`. Start workers with
clean context. Each brief starts with the absolute checkout path. Include the role
and file limits, both Codex guides, branch, base and commit, absolute spec and task
paths when applicable, evidence paths, review stage, prior decisions and holds.
Require the builder to read both the approved spec and task before coding.

Use the model and effort in `.codex/agents/<role>.toml` in place of Claude pins.
Bounded implementation starts on Luna. Keep the shared triggers for repeated
failures or unreliable checks. Escalate Luna to Terra, then Terra to Sol only
if the same threshold recurs or the risk calls for it. Record why and return
to the default for the next routine task.

If the host lacks a project role or a model must change, spawn a fresh generic
agent with the TOML’s `developer_instructions` and brief. Use `fork_turns="none"`
for explicit model and effort fields. Check the available models first. If the
host fixes the model, keep it and report the limit. Never substitute a personal
role for a missing project role.

## Worktrees

Stay on `develop` in the root. Map new `.claude/worktrees/` paths to `.worktrees/`.
Find existing checkouts with `git worktree list --porcelain`. Respect their owners.
For a new builder, resolve the skill’s fetched base and create the worktree
before dispatch. Run from the root with the task’s branch and path.

```sh
base_sha=$(git rev-parse --verify "$base^{commit}") &&
git worktree add -b "$branch" "$worktree" "$base_sha"
```

This replaces automatic isolation and the builder’s initial `git reset --hard`.
Verify the checkout root, branch and starting SHA before setup. Stop on mismatch.
Set the working directory for every command and use absolute edit paths.
In the assigned checkout, use the Nix shell, run `codegraph init` if installed,
then `uv sync`. Use `direnv exec . make check` or `nix develop -c make check`
where the checkout lacks direnv setup.

For reviews follow orchestrate section 2. Move the detached checkout to each
new review SHA and return the builder’s checkout to its branch after red proof.
For a release Ryan requests, apply
`P-1204-release-from-a-frozen-dated-branch` to section 10. Fetch develop and cut
`release-YYYY-MM-DD` from its tip using the UTC date. Add `b`, `c`, and so on for
repeat cuts. Fix the frozen branch by PR and bring fixes back to develop by PR.
Ryan merges landing and release PRs. Preview with
`python3 scripts/release-tag.py --rev HEAD`. The main merge date can differ from
the preview. After the merge, wait for both builds and publication. Retry a failed
run with `gh run rerun <run-id> --failed`. Fetch tags, inspect
`gh release view <tag>`, and compare `git rev-parse 'refs/tags/<tag>^{commit}'`
with the merge SHA before updating a box. On the first release PR, Ryan checks both
native jobs and compares the published tag with the merge SHA. Concurrent manual
tag edits during publication are unsupported.
