# M1 pull: brain-dongle pulls from hosts

Planned 2026-12-02. Changes how M1 (`docs/specs/m1-collector.md`) collects, not what it stores.
Why the direction flipped: ADR-0002.

## Goal

Brain-dongle collects every host's agent transcripts and atuin history on its own: an hourly
`bdongle pull --all` from 01:00 to 06:00 rsyncs each expected host's files into the same
`inbox/<host>/<source>/` tree as before and writes the host's `_ship.json` itself. The job runs as
ryan and uses ryan's own ssh setup (`~/.ssh/config`, keys, `known_hosts`), so a host that ryan can
already `ssh` into needs nothing more. Hosts install nothing.
Brain-dongle records every pull attempt, so `bdongle status` and the Slack alert can say a host
was unreachable and why. The HM shipper module and `bdongle ship` are gone. Start with
brain-dongle itself (local, no ssh) and cortex. Done = seven quiet nights for both, shown by
`bdongle status`.

## Approach

```
brain-dongle (NixOS module, runs as ryan, with ryan's ~/.ssh)
  bdongle-pull.timer  01:00..06:00 hourly, Persistent
    bdongle pull --all          for each [hosts.X] with a `pull` target:
      skip if an ok attempt started < 12 h ago (--force overrides)
      pull_attempts row: running
      rsync -rt --stats [-e "ssh -o BatchMode=yes ..."]
            <target>:.claude/projects/     → inbox/X/claude/
            <target>:.codex/sessions/      → inbox/X/codex/
            <target>:.pi/agent/sessions/   → inbox/X/pi/
      atuin: local → sqlite backup (as today)
             ssh   → rsync history.db + history.db-wal to staging → backup + integrity_check
                     → inbox/X/atuin/history.db
      inbox/X/_ship.json written last (same format; shipper_version = bdongle version)
      pull_attempts row: ok | failed | unreachable, error text
  bdongle-ingest      03:00, Wants+After=bdongle-pull (waits for that pull), then bdongle-alert@

pulled host (cortex): nothing new; ryan already logs in with his own key
```

Seams that stay: ingest, land, parsers and the heartbeat format do not change. Only the
side that fills the inbox changes, and it now lives on brain-dongle.

- **Targets.** `[hosts.X] pull = "local"` (brain-dongle's own home) or
  `pull = "ssh://[user@]host[:port]"`, where `host` may be an alias from ryan's `~/.ssh/config`
  (`ssh://cortex`). A reverse tunnel later is just `ssh://ryan@localhost:2222` or an alias for it. A host with no `pull` is still expected (alerts) but never pulled.
- **Remote paths are relative to the remote home** (`.claude/projects/`), as rsync reads them over ssh.
- **ssh is ryan's ssh:** keys, aliases and `known_hosts` come from `~/.ssh`. Code adds only
  `-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4
  -o ControlPath=none` (never prompt, fail fast, no shared master), plus `-p` from the target.
  rsync also gets `--timeout=600`. Keys used by the job must not need an agent or a passphrase
  (true for cortex's key, checked 2026-12-02).
- **Unreachable** = the first rsync to the host exits 255. The other sources are not tried
  that hour.
- **Absent** = rsync exits 23 and its stderr says `change_dir "…" failed: No such file or
  directory` for the source root. File counts come from `--stats` (`reg: N`; 0 when the line
  has no `reg:`).
- **atuin over ssh** copies `history.db` and `history.db-wal` in one rsync (with
  `--ignore-missing-args`, since the WAL may be absent), then snapshots the copy with the
  existing backup code and runs `pragma integrity_check`. A copy torn by a write mid-transfer
  fails the check, is retried once, then reported as a source error. The next hour or night
  catches up, and the parser upserts by atuin id.

### Schema (migration `0002_pull.sql`)

| Table | Key | Holds |
|---|---|---|
| `pull_attempts` | id | host, started_at, finished_at, status `running`/`ok`/`failed`/`unreachable`, error text |

`ok` = every source `ok` or `absent` and the heartbeat written. `failed` = any source `error` or
no heartbeat. A killed pull stays `running`.

### Config additions

```toml
[hosts.brain-dongle]
max_silent_nights = 1
pull = "local"
[hosts.cortex]
max_silent_nights = 1
pull = "ssh://cortex"
```

### Looking at it

- `bdongle pull <host> | --all [--force] [--dry-run]`: one line per host, `cortex: ok (claude 412,
  codex 3, pi absent, atuin 1)`, `cortex: skipped (ok at 2026-12-03 01:00)` or
  `cortex: unreachable: ssh: connect to host cortex port 22: Connection timed out`.
  `--dry-run` prints the rsync commands and touches neither the inbox nor the DB.
- `bdongle status`: `last pull` replaces `last ship`; a second line per host when its newest
  attempt was not `ok`: `  last attempt <YYYY-MM-DD HH:MM> <status>: <error>`.
- Slack: the silent-host line names the cause, e.g. `cortex has not been pulled for 2 nights
  (last 2026-12-01); last attempt 2026-12-03 06:00 unreachable: ssh: …`.
- psql:

```sql
select host, started_at, status, error from pull_attempts order by id desc limit 20;
select distinct on (host) host, started_at, status from pull_attempts order by host, id desc;
select host, max(started_at) from pull_attempts where status = 'ok' group by host;
```

## Out of scope

Corporate hosts (hd-mac, sparq-lappy), reverse tunnels (the target format already allows them),
darwin targets, a dedicated restricted ssh key, push as a fallback, changes to
ingest, land, parsers or the heartbeat format, deleting anything from the inbox or archive.

## Decisions

- Brain-dongle pulls; hosts install nothing and hold no key into brain-dongle (Ryan, 2026-12-02;
  ADR-0002; P-1202-brain-dongle-pulls-and-hosts-install-nothing, pending).
- The pull job runs as ryan with ryan's own ssh keys and config, not a dedicated restricted key:
  ryan keeps that ssh working everywhere anyway (Ryan, 2026-12-02;
  P-1202-collection-jobs-use-ryan-s-ssh-as-is, pending).
- Start with brain-dongle (local) and cortex; corporate boxes wait (Ryan, 2026-12-02).
- Unreachable boxes later reach brain-dongle through reverse ssh tunnels that brain-dongle
  controls (Ryan, 2026-12-02); the `ssh://user@localhost:port` target covers them.
- The HM shipper module and `bdongle ship` are removed, so no box can push by accident.
- No new alert kind: `silent_host` keeps its per-host threshold
  (P-1202-alert-thresholds-are-per-host) and gains the last attempt's error. A per-night
  "unreachable" alert would page every night a laptop sleeps.
- Hourly 01:00–06:00 with skip-if-ok-within-12 h, so a box that wakes late still gets pulled
  that night. Pulls after 03:00 are ingested the next night.
- Remote atuin is copied (db + WAL) and checked on brain-dongle, not snapshotted on the host,
  because the host may have no Python or sqlite3 (cortex has no `sqlite3`).
- Demo order: pull brain-dongle itself first, then cortex, then the Nix wiring
  (P-1202-show-real-data-on-this-box-first).
- Inspection: `bdongle pull --dry-run`, `bdongle status`, the psql above
  (P-1202-every-store-gets-a-cli-view-and-psql-queries).

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| PL-01 | `bdongle pull` for claude, codex and pi, local and ssh, with `pull_attempts` | — | pull this box into a temp inbox; `ingest`; `status` |
| PL-02 | atuin over pull | PL-01 | pull atuin locally and through a fake ssh; rows in `shell_commands` |
| PL-03 | Pull attempts in `status` and in the silent-host alert | PL-01 | `status` shows `last pull` and a failed attempt; `alert --dry-run` names the cause |
| PL-04 | NixOS pull timer; drop the HM shipper and `bdongle ship` | PL-02 | `nix flake check`; the module renders `pull` targets and the timer |

PL-02 and PL-03 can run in parallel once PL-01 merges. PL-04 waits for PL-02 (it moves the
atuin snapshot code out of `ship.py`). Nothing is plumbing-only.

**After the epic lands (human-run, not tasks):** release PR develop → main. Then in `~/code/nixos`:
drop `homeManagerModules.shipper` and `services.bdongle-ship` from `users/ryan/cli.nix`; drop
cortex's `linger` (no user timer needs it now); on brain-dongle set
`services.bdongle-ingest.hosts.brain-dongle.pull = "local"` and `hosts.cortex.pull = "ssh://cortex"`.
Rebuild brain-dongle, run `bdongle pull --all`, then watch `bdongle status` for seven nights.

## Open questions

- The job holds ryan's full ssh access to every host, the same as ryan's shell on brain-dongle.
  A dedicated key forced to `rrsync -ro` is the fallback if that ever needs narrowing (Ryan).
- Whether a torn atuin copy ever happens in practice. The retry and next-night catch-up cover
  it; watch `pull_attempts.error` (Ryan).

## Epic branch

`epic-m1-pull`, cut from `develop` after this spec PR merges.
