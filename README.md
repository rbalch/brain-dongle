# brain-dongle

<img src="docs/assets/braindongle-nix-zoom.png" alt="brain-dongle logo with a human face, a glowing green brain and a USB plug" align="right" width="240">

**Switch coding agents without teaching them the same lessons all over again.**

brain-dongle gives Claude Code, Codex, and pi a shared memory that runs on your own machines.
A correction you make in Claude Code on your laptop can change how Codex starts work on
your desktop a week later. No need to copy chat history or keep three sets of rules in sync.

You can search past work by meaning, see exactly why an agent got a piece of advice,
and test how well a local model predicts your decisions before letting it act for you.

The measure of success is simple. **Fewer repeat corrections.**

<br clear="right">

[How it works](#how-it-works) · [Code-Ryan](#code-ryan) · [Try it](#try-it) · [Setup and upgrades](#setup-and-upgrades)

## One lesson, three tools

Imagine you're working on a billing service. Claude Code edits a generated client. You stop it.

> Change the schema and regenerate the client. Hand edits disappear on the next build.

A few days later, you catch pi doing the same thing. Over several sessions, the same
correction keeps coming up. Each night, brain-dongle looks for patterns like this one.
Once it has enough evidence, it can save a lesson for the billing repo.

Next time you open Codex in that repo, it can start with a note like this one.

> **Billing service** · Edit the schema, then regenerate the client. Never edit the generated files directly.

Open an unrelated repo and that project rule stays out of the way.

You can see which sessions taught the lesson, which agents received it, and whether you
still had to step in. If the build changes, edit the lesson or retire it.

## How it works

### 1. Keep a searchable history

One machine pulls Claude Code, Codex, and pi transcripts plus Atuin shell history over SSH.
It reads the files in place, so collection needs no extra software running on your other
machines. It keeps the originals in a private archive and indexes the work in PostgreSQL.

Each request to an agent becomes an **episode**. It includes what you asked, the tools the
agent used, what it answered, and any work it handed to other agents.
Search for an error message or describe the problem in your own words. Filter by project
or start date, or look for episodes where you denied a tool call or interrupted the agent.

### 2. Turn repeated feedback into lessons

The nightly job, called a **dream**, asks a local model to read new episodes and compare
what it finds with existing lessons. It can add evidence to a lesson, flag a contradiction,
or propose a new one.

For automatic promotion, a lesson needs at least **three supporting episodes across two
sessions and two days**. Repeating yourself three times in one chat doesn't count. A
preference that applies everywhere needs evidence from two repos or an explicit statement
that you want it everywhere. An optional second model pass checks the evidence itself.

You can inspect the evidence, veto a bad lesson, or write your own wording. The model
leaves hand edits alone.

### 3. Give each session a useful start

[Session hooks](hooks/README.md) give a new session up to ten lessons that fit its working
directory. When an agent needs more, the [MCP server](hooks/MCP.md) lets it look up
lessons, search earlier work, or queue a “remember this” note for the next dream.
The hooks live in your user settings. Your projects need no extra files.

### 4. Check what helped

brain-dongle records which lessons each session received. It can then look for corrections
that followed a lesson and cases where a useful lesson may have been missing. You can
review the original exchange and decide whether the model got it right.

An optional Slack bot reports failed jobs, silent hosts, and changes to lessons. You can
also ask it for status without opening a terminal.

## Code-Ryan

**Can a local model learn which decisions you'd make?** Code-Ryan lets you test that
question on your own past work before you give it any authority.

- **Observe.** A Codex hook records a shell permission request and the model's prediction.
  You still make the call. A prediction or a successful command never counts as your vote.
- **Review.** Look at mistaken approvals first. See what the model knew at the time,
  correct its answer, and replay a revised policy on the same cases without running the commands.
- **Delegate selectively.** On a verified client in a trusted project, three matching
  approvals can make the fourth request eligible for automatic approval. You can inspect
  the exact rule, revoke it, or turn off all live approvals. Codex 0.178.0 lacks the
  evidence needed to verify those clicks, so approvals stay manual there.
- **Compare models.** Score models on the same reviewed examples. Test whether a faster
  model can screen episodes for the nightly job or help judge evidence and merge lessons.
- **Prepare training data.** Freeze reviewed examples, verify their sources and sharing
  permissions, and export them to private local storage. The Spark readiness check
  inspects the machine without starting a training run.

See the [Code-Ryan walkthrough](docs/code-ryan-cli.md) for the commands and the
[design](docs/specs/m5-code-ryan.md) for how approval rules and training sets work.

## Where the data goes

In Ryan's setup, a NixOS server runs the jobs, PostgreSQL 18 with pgvector, and the
agent API. A DGX Spark runs the models over HTTP. The server needs no GPU. You can
collect and search by keyword with the Spark offline.

The archive keeps original files indefinitely so you can rebuild the index or try a
different model later. **Treat the archive, database, and exports as private.**
Approval observations keep the full command and description and send them to the
configured model. The nightly decision recap sends only counts to Slack.

## Try it

Try the [agent console](docs/agent-console.md) with `make demo-console`.
The offline demo shows how to review work across machines. Use `bdongle console`
to [add SSH boxes and connect selected sessions](docs/console-roster.md)
or manage file-based watches. It starts empty.

On a configured server, run these from a project directory. The last command previews
what the next session would see without logging the preview.

```bash
bdongle status
bdongle search "generated client" --corrected --text-only
bdongle episodes list --corrected --limit 5
bdongle lessons list
bdongle prime --cwd "$PWD" --dry-run
```

| To inspect | Run |
|---|---|
| Nightly work, lesson changes and recent runs | `bdongle dreamer` |
| Lessons agents received | `bdongle served` |
| Notes agents asked to save | `bdongle remembered` |
| How well the evidence judge did on your labels | `bdongle judge score --misses` |
| Recent decisions and review queues | `bdongle decisions status --days 30` |
| What happened after agents received lessons | `bdongle decisions outcomes` |
| The next decision recap | `bdongle decisions recap --preview` |
| Saved training sets | `bdongle train sets` |

### Watch a dream

Try `make demo-dreamer` in a checkout, or press **5** in `make demo`.
The demo uses synthetic examples and needs no database. Press **n** to
see a wait, a stale report, a failure and a finished run. Press **r** to restart.

On the collector, run `bdongle dreamer` after applying migrations 0038 and
0039 with `bdongle db migrate`. The viewer reads the local database. It
never starts or stops a job. Use a private terminal for lesson evidence.

| Key | View | What to look for |
|---|---|---|
| **1** | Watch | The batch size stays fixed. Processed counts each saved reflection or screen skip once. After 90 seconds of silence, check the last report time. |
| **2** | Activity | The five latest changes since the run started can include manual edits. In the demo, select the held fixture rule and press Enter to see why the judge rejected an example. |
| **3** | Morning | Compare seven finished runs. The queue and seven-day repeat counts always describe current work. |

Use **Tab** to switch views, **j/k** or arrows to select, **Enter** for details,
**Esc** to return and **Space** to pause refresh. Press **?** for help or **q** to quit.
For one snapshot, run `bdongle dreamer morning --plain` or redirect output.
Plain Activity includes rules and counts and omits private exchanges.

## Setup and upgrades

### Explore the CLI

With Nix flakes enabled, run the CLI without installing a service or connecting to a database.

```bash
nix run github:rbalch/brain-dongle/v0.8.0 -- --help
```

<details>
<summary><strong>Set up a collector on NixOS</strong></summary>


Add `braindongle.url = "github:rbalch/brain-dongle/v0.8.0";` to your flake inputs.
Pass the input to your NixOS configuration and import its module. This example collects
from the server itself and a laptop reachable via the service user's SSH config.

```nix
{ inputs, ... }: {
  imports = [ inputs.braindongle.nixosModules.default ];

  services.bdongle-ingest = {
    enable = true;
    user = "ryan";
    hosts.desktop.pull = "local";
    hosts.laptop.pull = "ssh://laptop";
  };
}
```

Use your own user and host names. Give the service user access to a local PostgreSQL
database named `braindongle` with the `vector` extension enabled. The module installs
`bdongle` and writes `/etc/bdongle/config.toml`. After rebuilding, run the migration
below as the service user. Preview collection with `bdongle pull --all --dry-run`.

By default, the server tries to pull hourly from 01:00 through 06:00 and ingests at
03:00. With models configured, it embeds episodes at 04:00 and starts the dream at
04:30. The dream yields to other users of the Spark and stops by 07:00.

</details>

### Upgrade an existing server

**Before upgrading an enabled NixOS collector**, decide whether to keep
private practice cases. The collector now saves copies of direct commands,
whole Codex wrappers, context and outcomes in local PostgreSQL after successful
scheduled ingest and episode build. This includes previously archived calls
across hosts. It can increase disk use. To opt out of automatic refresh, set
`services.bdongle-ingest.practiceCollect = false;` before rebuilding.
Manual collection still works. The refresh makes no model requests.
See the [private review walkthrough](docs/code-ryan-cli.md#private-practice-collection).

Update the flake input and lock file, rebuild, then run these before using the new CLI.

```bash
bdongle --version
bdongle db migrate
bdongle status
```

The pull and ingest jobs also apply pending migrations. It's safe to repeat the command.
If `status` reports a missing table such as `decision_screen_skips` after an upgrade,
run `bdongle db migrate` before retrying.

<details>
<summary><strong>Connect models and agents</strong></summary>


Add these settings under [`services.bdongle-ingest`](nix/nixos-ingest.nix) as needed.

| Feature | Settings |
|---|---|
| Search by meaning | `embedUrl` and `embedModel` |
| Nightly lessons | Add `llmUrl` and `llmModel` to the embedding setup |
| Session hooks and MCP | `serve = true;` and a root-only `secretsFile` containing `serve_token` |
| Decision model | `decisionUrl` and `decisionModel`. Use the server origin without `/v1` |
| Nightly decision review | Enable `decisionNightly` with the dream and Decision model configured |
| Approval observations | Enable `approvals` with the server and Decision model, then [enroll each host](hooks/README.md#codex-approval-observations) |

Check the Decision model with a synthetic request before connecting a hook.

```bash
bdongle decisions health
bdongle decisions probe --fixture approval --show-request
```

</details>

## Development

Use `develop` for contributions. The `main` branch tracks releases. In a fresh
clone, start with the following commands. The Git setting tells Seshat where
to find approved specs and applies to all linked worktrees in that clone.

```bash
git fetch origin
git switch develop
git config --local seshat.base refs/remotes/origin/develop
nix develop
uv sync --locked
make check
```

The development shell includes [Seshat](https://github.com/rbalch/seshat).
Start a new Codex or Claude Code session in that shell and describe a feature
with `$seshat` or `/seshat`. Both skills ship with the repo.

1. Review the spec, runnable examples and starting results in one PR.
2. After the spec merges, ask the agent to resume the feature by name.
   Follow local tasks with `seshat watch` or get a snapshot with `seshat progress`.
3. Review the implementation and before-and-after results in a second PR.

Git shares `features/<name>/` and review findings under `ledger/`. Seshat
shares live tasks across worktrees in one clone. A fresh clone starts without
that task history. Fetch `origin/develop` again after merges.

See [AGENTS.md](AGENTS.md) for review guidance, [earlier specs](docs/specs/)
for past work and [design decisions](docs/adr/) for context.

### Tests

Each pytest run starts a fresh PostgreSQL 18 cluster with `vector` in a private directory under `/tmp`. It uses a
local Unix socket and shares one database across workers, each with its own
schema. This costs one server start and temporary disk space per run. Pytest
stops the server and removes its files on exit. If shutdown fails, pytest
reports the directory for recovery.

For an existing test database, set `BDONGLE_TEST_DATABASE_URL` to a database
whose name ends in `_test` and already has `vector` enabled. Pytest uses that
database as provided. CI uses this option for its PostgreSQL service.

## Releases

When Ryan requests a release, cut `release-YYYY-MM-DD` from the fetched
`origin/develop` tip using the UTC date. Append `b`, `c` and so on for further
cuts that day. Open a PR from that frozen branch into `main` for Ryan to merge.
Apply fixes by PR to the release branch and bring them back to `develop` by PR.

Preview with `python3 scripts/release-tag.py --rev HEAD`. The main merge
date may produce a different tag. Both Linux builds must pass before merge. Wait
for publication, and retry a failed run with `gh run rerun <run-id> --failed`.
Fetch tags, inspect `gh release view <tag>`, and compare
`git rev-parse 'refs/tags/<tag>^{commit}'` with the merge SHA before updating a
box. On the first release, Ryan checks both native builds and the published SHA.
Do not edit tags manually during publication.
