# M1: nightly collector + raw store

Planned 2026-12-02. Context: `/home/ryan/code/braindongle/docs/decisions.md` ("Collection",
"Storage", "Milestone 1") and `/home/ryan/code/braindongle/docs/architecture-sketch.md`.

## Goal

Every host ships its agent transcripts (Claude Code, Codex, pi) and atuin history to
brain-dongle each night. Brain-dongle lands each file by content hash, keeps a copy in a
local archive that restic backs up, and parses it into records: sessions, turns, tool
calls and shell commands, keyed by each tool's own ids. `bdongle status` shows counts per
host and source, the last ship per host, the last ingest, and how many quiet nights in a
row. Slack gets one line per failure and nothing when all is well. Done = seven quiet
nights on every reachable host, shown by `bdongle status`.

## Approach

```
host (HM module, systemd user timer 01:00 Persistent / launchd 01:00)
  bdongle ship --dest ryan@brain-dongle:/var/lib/braindongle/inbox
    rsync -rt (no --delete) ~/.claude/projects/      → inbox/<host>/claude/
    rsync -rt               ~/.codex/sessions/       → inbox/<host>/codex/
    rsync -rt               ~/.pi/agent/sessions/    → inbox/<host>/pi/
    sqlite backup of ~/.atuin/data/history.db → staging → inbox/<host>/atuin/history.db
    heartbeat, written last                         → inbox/<host>/_ship.json

brain-dongle (NixOS module, systemd service as ryan, 03:00 Persistent)
  bdongle ingest   land:  walk inbox → sha256 → raw_files + file_versions
                          → copy to archive/<sha[:2]>/<sha> (restic path)
                          → read _ship.json → ships
                   parse: newest unparsed version per (host, source, path)
                          → parsers/<source>.py yields records → store upserts
  bdongle alert    ingest failed / parse errors / host silent > N nights → Slack webhook
```

Seams:

- **Shippers only read.** Tool files are never opened for writing. atuin is read through
  SQLite's backup API (read-only URI) because recent rows sit in `history.db-wal`; copying
  `history.db` alone loses them. atuin's `key` file never ships. Codex ships `sessions/` only
  (never `auth.json`).
- **Parsers are pure.** `brain_dongle/parsers/<source>.py` reads one archived file and yields
  record dataclasses (`brain_dongle/records.py`). It never touches the DB. It is the only code
  that knows its tool's format. Ingest finds parsers by module name, so adding one edits no
  shared file. A source with no parser lands but is not parsed.
- **CLI subcommands are discovered** from `brain_dongle/commands/<name>.py` (each exposes
  `register(subparsers)`), so parallel tasks do not edit one CLI file.
- **Everything is idempotent.** Landing skips a (host, source, path, sha) it has seen.
  Records upsert on (source, tool id). `bdongle ingest --reparse [--source S]` deletes that
  source's records and rebuilds them from the archive, newest version per path. Running
  it twice gives the same row counts.
- **Raw is immutable.** Archive files are written once (temp file, fsync, rename) and never
  rewritten. The inbox only grows.

### Schema (one migration, `src/brain_dongle/migrations/0001_m1.sql`)

| Table | Key | Holds |
|---|---|---|
| `schema_migrations` | `version` | applied migration files |
| `raw_files` | `sha256` | size, archive path, first seen |
| `file_versions` | id; unique (host, source, rel_path, sha256) | seen_at, parsed_at, parse_error |
| `ships` | (host, shipped_at) | shipper version, per-source result (jsonb) from `_ship.json` |
| `ingest_runs` | id | started/finished, status `running`/`ok`/`failed`, files landed/parsed, parse error count, error text |
| `alerts` | id | sent_at, kind, host, message, delivered |
| `sessions` | id; unique (source, source_session_id) | host, parent_session_id (subagents), cwd, git_branch, model, title, started/ended, file_version_id, meta jsonb |
| `turns` | id; unique (source, source_turn_id) | session_id, parent_source_turn_id, seq, role `user`/`assistant`/`system`, ts, text, **interrupted**, model, file_version_id, line, raw jsonb |
| `tool_calls` | id; unique (source, source_call_id) | turn_id, name, input jsonb, output, is_error, **outcome** `ok`/`error`/`denied`/`interrupted`/`unknown`, **denied_by** `user`/`policy`/null, ts, file_version_id, line |
| `shell_commands` | id; unique (host, source_command_id) | ts, duration_ms, exit_code, command, cwd, shell_session, hostname, deleted_at, file_version_id |
| view `corrections` | | kind `denied_call`/`interrupted_call`/`interrupted_turn`, source, session_id, turn_id, tool_call_id, ts, denied_by |

Every record row carries a NOT NULL `file_version_id` (its provenance). Tool ids where a tool has none of its own: `<session id>:<line>` (files are append-only, so
the line number is stable). pi entry ids are short, so they are scoped as
`<session id>:<entry id>`. All times are `timestamptz`, UTC.

Correction markers seen in real files on 2026-12-02 (formats only, no content):

- Claude Code: a user record's `permissionDecision.decision == "reject"`, with `source`
  `user_reject` → denied_by `user`, `config` → `policy`. Interrupt: the text
  `[Request interrupted by user` in a user message. The turn it cut off is marked interrupted.
- Codex: `event_msg` `turn_aborted` with `reason: "interrupted"`. No denial was found in
  local data. The denial marker is a guess, to be checked when one shows up.
- pi: no approval step, so no denials. The interrupt marker (likely
  `stopReason: "aborted"`) is a guess.

### Config

`bdongle` reads TOML from `$BDONGLE_CONFIG` (default `/etc/bdongle/config.toml`; a missing file
means defaults and no expected hosts). `$BDONGLE_DATABASE_URL` overrides `database_url`.

```toml
database_url = "postgresql:///braindongle"
inbox = "/var/lib/braindongle/inbox"
archive = "/var/lib/braindongle/archive"
slack_webhook_credential = "slack-webhook"   # systemd credential name; never logged
# slack_webhook_file = "/etc/bdongle/slack-webhook"   # alternative outside systemd; set only one
[hosts.brain-dongle]
max_silent_nights = 1
[hosts.x1]
max_silent_nights = 3
```

Tests use `$BDONGLE_TEST_DATABASE_URL` (default `postgresql:///braindongle_test`). The test
fixture refuses any database whose name does not end in `_test`. CI runs a `postgres:18`
service container for the tests (GitHub's runner, not a local Docker install).

### Heartbeat `_ship.json`

```json
{"host": "x1", "shipped_at": "2026-12-03T01:00:04Z", "shipper_version": "0.1.0",
 "sources": {"claude": {"status": "ok", "files": 412},
             "codex": {"status": "absent"},
             "atuin": {"status": "error", "error": "rsync exit 23"}}}
```

`status` is `ok`, `absent` (source dir missing; not a failure) or `error`.

### Looking at it

- `bdongle status`: one row per host (expected or seen): last ship, then per source files
  landed and records (sessions or commands). Footer: last ingest run and status, and
  `quiet nights in a row: N`. A quiet night is an `ok` ingest run with zero parse errors and
  no alert that day.
- `bdongle show`: the 20 newest sessions. `bdongle show <id-prefix>`: one session's turns
  and tool calls, with `DENIED(user|policy)` and `INTERRUPTED` flagged.
- `bdongle alert --dry-run`: the lines Slack would get.
- psql (`psql braindongle`); these queries were not run yet, since the schema lands in T-01:

```sql
select source, host, count(*) from sessions group by 1, 2 order by 1, 2;
select * from corrections order by ts desc limit 20;
select started_at, status, files_landed, parse_errors, error from ingest_runs order by id desc limit 7;
select host, max(shipped_at) from ships group by host;
select rel_path, parse_error from file_versions where parse_error is not null;
```

## Out of scope

Episodes, embeddings, lessons, MCP server, hooks, git and notes sources, the Codex
`*.sqlite` stores, a Rust rewrite (Python stays for now; Ryan, 2026-12-02), deleting anything from the inbox or archive, a web UI, Slack bot
features (threads, DMs, replies).

## Decisions

- Demo order is ingest first, then shipper, then Nix wiring (Ryan, 2026-12-02; P-1202-show-real-data-on-this-box-first, pending).
- Inspection is `bdongle status` + `bdongle show` + the psql queries above (Ryan; P-1202-every-store-gets-a-cli-view-and-psql-queries, pending).
- Silent-host threshold is per host: 1 night for always-on boxes, 3 for laptops (Ryan; P-1202-alert-thresholds-are-per-host, pending).
- Boxes pick up the modules only from `main`: release PR first, then the nixos input (Ryan; P-1202-nixos-builds-braindongle-from-main-only, pending).
- Migrations are plain numbered SQL files with a small runner, not alembic: ADR-0001.
- Slack goes through an incoming webhook, not a bot. Alerts and the later recap only post. The URL lives in a root-only (0600) file and reaches the alert unit through systemd `LoadCredential`, so the file stays root-only and only the alert unit receives it. While that unit runs (a few seconds nightly), other processes of the same user may be able to read its credentials directory.
- The nixos repo takes this flake as an input, the same pattern as ouija: `homeManagerModules.shipper`, `nixosModules.ingest`.
- The inbox mirrors without `--delete`. Files that age out on a host stay, which closes a data-loss path for about 11 MB a month.
- The brief's local archive (restic-backed, so it reaches the NAS) replaces the NAS archive in `decisions.md`.
- Correction markers live on the rows they affect (`tool_calls.outcome`/`denied_by`, `turns.interrupted`), and the `corrections` view joins them.
- The Python deps are psycopg 3 only (in nixpkgs). The CLI uses argparse and TOML uses tomllib.
- The atuin snapshot uses Python's `sqlite3` backup API, read-only, so hosts need no `sqlite3` binary. There is no read-write fallback, because closing a normal connection checkpoints into atuin's file. SQLite may create `history.db-shm` beside atuin's DB when it is absent; Ryan allowed this (2026-12-02).
- Each parse step reads the newest version of a path only. Files are append-only, so it covers the older ones.

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| T-01 | Skeleton CLI, config, migrations, full schema | — | `bdongle --help`; `bdongle db migrate`; `\dt` lists the tables |
| T-02 | `bdongle ingest`: land, parse loop, reparse; `bdongle status` | T-01 | ingest a synthetic inbox; status shows hosts, files, last ship |
| T-03 | Claude Code parser | T-02 | ingest the fixture; sessions/turns/tool_calls rows, a denied call, an interrupt |
| T-04 | Codex parser | T-02 | same, for Codex fixtures |
| T-05 | pi parser | T-02 | same, for pi fixtures |
| T-06 | atuin parser | T-02 | shell_commands rows from a fixture DB; soft-deletes carried |
| T-07 | `bdongle show` | T-02 | list sessions; one session with flags |
| T-08 | `bdongle ship` | T-01 | ship fake tool dirs to a local dest; inbox tree + `_ship.json`; WAL rows included |
| T-09 | Flake package + HM shipper module + NixOS ingest module | T-08 | `nix build .#bdongle`; `nix flake check` evaluates both modules |
| T-10 | `bdongle alert` | T-02 | `--dry-run` prints a silent-host line and a failed-ingest line |

Parallel once T-02 merges: T-03, T-04, T-05, T-06, T-07, T-10. T-08 can start once T-01 merges.
Nothing here is plumbing-only.

**After the epic lands (human-run, not tasks):** release PR develop → main. In
`~/code/nixos`: add the `brain-dongle` input, enable `nixosModules.ingest` on brain-dongle
(expected hosts and thresholds, webhook file), enable `homeManagerModules.shipper` on every
profile, authorize each host's SSH key on brain-dongle, and set `linger` for ryan on
always-on Linux boxes so user timers run without a login. Then watch `bdongle status` for
seven nights.

## Open questions

- Codex's denial marker and pi's interrupt marker. Owner: the T-04/T-05 builders guess
  from upstream source if they can, flagged in the PR. Confirm on the first real denial
  or interrupt (Ryan).
- Claude `--resume` may copy message uuids into a new session file, and upsert-by-uuid then
  moves the turn to the newer session. Accepted for M1; revisit with episodes.
- Which channel the webhook posts to (Ryan, when creating the webhook).
- Resolved: webhook vs bot. Webhook, chosen by Ryan on 2026-12-02.

## Epic branch

`epic-m1-collector`, cut from `develop` after this spec PR merges.
