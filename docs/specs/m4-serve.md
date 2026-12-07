# M4 serve: agents get Ryan's lessons

Planned 2026-12-07. Builds the serving side of the brainstorm (`docs/decisions.md`, *Serving*: SessionStart
hook + MCP server) on the M3 lessons. Ryan's notes from the M3 live check are in
`/home/ryan/code/braindongle/docs/open-questions.md` (*M4 notes*).

## Goal

Any agent on any host (Claude Code, Codex, pi) starts a session already holding the few live lessons that fit
where it is working, and can ask braindongle for more, search past episodes, or save a "remember this". Every
serve is logged against the tool's session id, so a later milestone can pin a correction on the lessons that
session was given. Done = a Claude Code, a Codex and a pi session on brain-dongle each start with lessons, a
Claude session on cortex does too, `bdongle served` shows all four, and an MCP `remember` is filed by the next
dream.

## Approach

```
client host (brain-dongle, cortex, sparq-hd via its reverse tunnel)
  Claude / Codex SessionStart hook ── curl POST /prime?tool=… ──┐   body: the tool's hook JSON (session_id, cwd)
  pi extension (before_agent_start) ── fetch POST /prime?tool=pi ┤   headers: bearer token, X-Git-Remote, X-Host
  any MCP client ───────────────────── streamable HTTP /mcp ──────┤   tools: lessons, search, remember
                                                                  ▼
brain-dongle: bdongle serve (one daemon, port 8765, tailnet + localhost, token on every request)
  prime.pick(place) ─▶ ≤10 live lessons ─▶ serves + serve_lessons (the served log)
  remember ─▶ remembered (queue) ─▶ nightly dream files it: kind + scope + merge ─▶ lessons
```

- **Place.** The hook sends the session's `cwd` and its git `origin` URL. The repo is the remote's last path
  part without `.git`, or the folder name when there is no remote. Org candidates are the remote's other path
  parts (owner, groups) and the two folders above the repo folder. Matching is case-insensitive.
- **What is served.** Live lessons only. A `repo` lesson matches the repo; an `org` lesson matches an org
  candidate; a `global` lesson is served only when its kind is preference, behavior or workflow. Facts and
  decisions are never served outside their repo or org, even when marked global. `language` lessons are not
  served at session start (the hook does not know the language); the MCP `lessons` tool can ask for one.
- **Budget.** At most 10 lessons and 3,200 characters of lesson lines (about 800 tokens), ranked repo, org,
  global, then by supporting evidence, then newest. The rest is a `lessons` call away.
- **One reply shape for both hooks.** Claude Code and Codex both read
  `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "…"}}` from a SessionStart hook,
  so `/prime` answers that for `tool=claude|codex` and `{"text": "…"}` for `tool=pi`. A failed or slow call (curl
  `-m 3`) leaves the session to start without lessons.
- **Served log.** Every prime and every MCP `lessons` reply writes a `serves` row (tool, via, session id, host,
  cwd, repo) and one `serve_lessons` row per lesson. The hook's `session_id` is the same id ingest stores as
  `sessions.source_session_id`, which is how a later milestone joins serves to episodes. MCP calls carry no
  session id; those rows have none.
- **Remember.** The MCP `remember` tool only queues the text (with an optional scope Ryan stated). The nightly
  dream files the queue on the Spark: the model picks kind and scope (a stated scope wins), then the M3 merge
  makes a new candidate or reinforces a match. A remembered lesson is a candidate with no episode evidence; the
  episode where Ryan said it becomes evidence when the reflector reads it. Nothing goes live on one sighting
  (P-1204-lessons-go-live-on-three-sightings).
- **Daemon.** `bdongle serve` is one Starlette app: the MCP SDK's streamable HTTP app at `/mcp` and a custom
  route `/prime`, behind one bearer-token check. NixOS runs it as `bdongle-serve.service`, with the port open on
  `tailscale0` only, and the token loaded from the secrets file with `LoadCredential`.

### Schema

Migrations are numbered up front. Each task owns its own, and once one is applied to the real DB it is frozen.

| Migration | Task | Tables |
|---|---|---|
| `0013_serves.sql` | SV-01 | `serves` (at, tool, via, source_session_id, host, cwd, repo), `serve_lessons` (serve, lesson, position) |
| `0014_remembered.sql` | SV-03 | `remembered` (at, text, stated scope, tool, host, cwd, repo, filed_at, lesson_id, error) |

Primary keys only, no `unique` constraints.

### Looking at it

- `bdongle prime --cwd PATH [--remote URL] [--dry-run]`: exactly what a session there would get.
- `bdongle served [--limit N] [--session ID]`: the served log.
- `bdongle remembered`: the remember queue, filed or not.
- `bdongle status` adds `served 24h …` and `remembered … waiting`.
- `curl -s -H "Authorization: Bearer …" -d '{"cwd": "…"}' http://brain-dongle:8765/prime?tool=claude`
- psql:

```sql
select tool, via, count(*) from serves where at > now() - interval '7 days' group by 1, 2;
select l.id, l.rule, count(*) from serve_lessons s join lessons l on l.id = s.lesson_id group by 1, 2
  order by 3 desc limit 20;
select * from remembered order by id desc limit 10;
```

## Out of scope

- Decay and demotion from pushback after a serve, and a veto through a cited lesson (M5; they need weeks of
  served logs).
- Seeding lessons from repo files (P-1207-lessons-grow-from-sessions-not-old-files).
- A client CLI on hosts; braindongle acting on client boxes.
- Slack commands over lessons.
- Wiring hosts: the nixos tab adds the hooks, the MCP entries, the pi extension and the token file to
  `~/code/nixos`; sparq-hd is wired by hand.

## Decisions

- **M4 is the hook, MCP and the served log.** Decay waits (Ryan, 2026-12-07).
- **One server on brain-dongle, nothing installed on clients** (Ryan, 2026-12-07;
  P-1207-agents-reach-braindongle-through-one-server, pending).
- **Streamable HTTP MCP on the tailnet** (Ryan, 2026-12-07).
- **A bearer token on every request** (Ryan, 2026-12-07; P-1207-the-server-takes-a-token-on-the-tailnet-too,
  pending; P-1203-secrets-live-in-one-root-only-toml-file).
- **All three tools: Claude Code, Codex, pi** (Ryan, 2026-12-07).
- **No seed; live lessons only** (Ryan, 2026-12-07; P-1207-lessons-grow-from-sessions-not-old-files, pending).
- **At most 10 lessons, about 800 tokens** (Ryan, 2026-12-07; P-1207-session-start-stays-small, pending).
- **Facts and decisions stay in their repo or org** (Ryan, 2026-12-07; P-1207-only-how-ryan-works-crosses-repos,
  pending).
- **Remember: the model picks the scope unless Ryan states one; it is not live on one sighting** (Ryan,
  2026-12-07; P-1207-remember-scope-is-the-model-s-unless-ryan-says, pending;
  P-1204-lessons-go-live-on-three-sightings).
- **MCP search stays home unless the agent has a reason** (Ryan, 2026-12-07, during SV-03 review;
  P-1207-search-stays-home-unless-the-agent-has-a-reason). Home is the caller's repo root by whole-folder path
  prefix (worktrees cut to their repo, `~`, `~/code` and `/` are not repos), widened to the owner folder only when
  it matches the remote; `wide=true` searches all and marks hits outside the caller's place. The `bdongle search`
  CLI stays unscoped.
- **Remember is filed at night,** so the daytime server never waits on the Spark's chat model
  (P-1203-nightly-gpu-jobs-yield-to-ryan).
- **Demo order:** preview, Claude hook, MCP, Codex and pi, Nix (Ryan, 2026-12-07;
  P-1202-show-real-data-on-this-box-first).
- **New dependency:** the MCP Python SDK, `mcp` 2.3.0 (current on PyPI and in nixpkgs, 2026-12-07). In 2.x
  `FastMCP` is `mcp.server.mcpserver.MCPServer`.

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| SV-01 | `bdongle prime` and `bdongle served`: pick lessons for a place, log the serve | — | `prime --cwd ~/code/braindongle/brain-dongle --dry-run`, then without `--dry-run`; `served` |
| SV-02 | `bdongle serve`: the daemon, `/prime`, the token, the Claude Code hook | SV-01 | run the daemon, curl `/prime`, start a Claude session with the hook |
| SV-03 | MCP at `/mcp`: `lessons`, `search`, `remember`; `bdongle remembered` | SV-02 | `claude mcp add` the server, ask for lessons and save a remember |
| SV-04 | `dream` files the remember queue | SV-03 | `dream --limit 0`, then `remembered` shows the lesson |
| SV-05 | Codex hook and pi extension | SV-02 | a Codex and a pi session start with lessons; `served` shows both |
| SV-06 | NixOS `bdongle-serve` unit | SV-02 | `nix flake check`; the module renders the unit and the firewall rule |

- SV-03, SV-05 and SV-06 run in parallel after SV-02. SV-04 follows SV-03.
- No task is plumbing-only.

**After the epic lands (human-run):**

1. Add `serve_token` to `/etc/bdongle/secrets.toml` (`openssl rand -hex 32`).
2. Open the release PR.
3. In `~/code/nixos`: enable the serve unit, and on each host add the hooks, the MCP entry, the pi extension and
   the token file (the snippets are in `hooks/`).
4. On sparq-hd, add `-L 8765:localhost:8765` to its reverse tunnel and wire it by hand.

## Open questions

- Whether pi's session id from the extension is the id ingest stores. If not, pi serves cannot be joined to
  episodes until it is mapped (SV-05 checks it).
- Whether 10 lessons is the right number once there are hundreds of live ones (Ryan, after a week of
  `served`).
- Whether org matching by folder names gives false matches (Ryan, after a week of `served`).

## Epic branch

`epic-m4-serve`, cut from `develop` after this spec PR merges.
