# brain-dongle

The code for **braindongle**, a personal continual-learning system: collect what Ryan and
his agents do across every machine, distill it into lessons, and feed those lessons back to
any agent (and, later, into local model training).

Status: scaffold only. No application code yet. The first milestone is a nightly
collector plus raw store; see "Where things are" below.

## How it fits together

```
every host ──nightly rsync──▶ brain-dongle (Postgres + pgvector, all non-LLM work)
                                   │
                                   ├─▶ MCP server, SessionStart hook, `bdongle` CLI
                                   └─▶ DGX Spark over HTTP (reflection, training)
```

- **Sources (first):** Claude Code, pi and Codex transcripts; atuin shell history.
- **Storage:** PostgreSQL 18 + pgvector on brain-dongle (`psql braindongle`), declared in
  `~/code/nixos/hosts/brain-dongle/postgres.nix`. Raw files are kept forever; everything
  derived can be rebuilt.
- **Deployment:** brain-dongle pulls from each host over ssh as ryan, with ryan's own ssh
  setup (ADR-0002); hosts install nothing. This repo's flake exports the NixOS module
  `~/code/nixos` imports for pull and ingest on brain-dongle.

## Getting started

Needs Nix with flakes, and direnv.

```bash
direnv allow        # or: nix develop
uv sync
make check          # the single gate; must be green
```

`make help` lists every target.

## How work happens

Plan with `/planner` (on `develop`), which writes a spec to `docs/specs/` and task files to
`tasks/`. Build with `/orchestrate tasks/<slug>`: worktree per task, acceptance tests first,
two reviewers, one squashed PR per task. `make tasks` shows status from PR state.
`AGENTS.md` is the contract for agents; `docs/governance-harness.md` explains the rules
system.

## Where things are

| Path | What |
|---|---|
| `../AGENTS.md`, `../docs/` | Project context, outside this repo: vision, decisions, architecture sketch, open questions, the brainstorm log |
| `AGENTS.md` | Agent contract and working context for this repo |
| `docs/specs/`, `docs/adr/` | Specs and decision records, written by the planner |
| `governance/` | Decisions, generated rules view (`governance/views/RULES.md`) |
| `controls/` | Executable checks that enforce the rules |
| `src/brain_dongle/` | The package (CLI entry point will be `bdongle`) |
| `flake.nix` | Dev shell, package, NixOS module |

## Releases

Ryan requests a release and merges its frozen `release-YYYY-MM-DD` branch into
`main`. Preview with `python3 scripts/release-tag.py --rev HEAD`. The main merge
date may produce a different tag. Both Linux builds must pass before merge. Wait
for publication, and retry a failed run with `gh run rerun <run-id> --failed`.
Fetch tags, inspect `gh release view <tag>`, and compare
`git rev-parse 'refs/tags/<tag>^{commit}'` with the merge SHA before updating a
box. On the first release, Ryan checks both native builds and the published SHA.
Do not edit tags manually during publication.
