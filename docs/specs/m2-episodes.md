# M2 episodes: episodes, full-text and vector search

Planned 2026-12-03. Builds layer 3 of the brainstorm (`raw → records → episodes → lessons → training
examples`) on the M1 records, and the search that M3 (dreaming: the reflector writing lessons) and M4
(MCP server, SessionStart hook) will use.

## Goal

Every real message Ryan typed to an agent becomes an **episode**: his ask, everything the agent did
until his next message (tool calls and the subagents it spawned included), and the agent's final reply.
Episodes are rebuilt from records every night, flagged `corrected` when they hold a denied or
interrupted call or turn, and searchable with `bdongle search`: Postgres full-text over the whole
episode for exact strings, and Qwen3-Embedding-8B vectors (served on the DGX Spark) over the ask and
final reply for meaning, blended into one ranking. Done = Ryan finds past work by topic and by an exact
error string, from real data, and `bdongle status` shows episode and embedding counts.

## Approach

```
records (M1)                               nightly on brain-dongle
 sessions / turns / tool_calls  ──▶ bdongle episodes build        (plain code, in bdongle-ingest)
                                     episodes, episode_subagents, episode_builds
                                     + search tsvector (whole episode)
                                ──▶ bdongle embed                 (bdongle-embed, 04:00)
                                     ask + final reply → POST /v1/embeddings (Spark, Qwen3-Embedding-8B, 2048 dims)
                                     embeddings (text_sha256, model) halfvec(2048), cached by text hash
 bdongle search "q"  ── full-text rank (tsvector) ─┐
                     ── query vector (Spark) ──────┴─▶ reciprocal-rank fusion ─▶ episodes
```

- **What is an ask.** A `user` turn in a top-level session (not a subagent session) whose text, after
  stripping any leading `<system-reminder>…</system-reminder>` blocks and whitespace, is non-empty and
  does not start with an injected prefix: `<task-notification>`, `<local-command`, `<bash-input>`,
  `<bash-stdout>`, `<bash-stderr>`, `Caveat:`, `This session is being continued`, `[Request interrupted`,
  `# AGENTS.md instructions`, `<environment_context>`, `<user_instructions>`, `<user_shell_command>`,
  `<recommended_plugins>`, `Base directory for this skill`. Slash commands (`<command-message>`/`<command-name>`) are asks; their ask text
  is `/<name> <args>`. Turn counts by class on 2026-12-03: about 5,200 plain Claude asks, 740 Codex,
  308 pi; 3,535 subagent prompts, 893 task notifications, 1,292 system reminders are not asks.
- **Boundaries.** An episode runs from its ask turn up to (not including) the session's next ask turn;
  episodes in a session link to the previous one (`prev_episode_id`), so M3 can read "Ryan's next message
  pushed back on this". A subagent session attaches to the episode of its parent whose time window holds
  the subagent's `started_at`.
- **Derived and rebuildable.** A session's episodes are rebuilt when the newest `file_version_id` across
  it and its subagents changes (`episode_builds.fingerprint`); `--rebuild` rebuilds all. Episode ids stay
  stable across rebuilds (upsert on `ask_turn_id`), because M3's lessons will link to them.
- **Embedding** speaks only the OpenAI `/v1/embeddings` API (`embed_url`, `embed_model`, 2048 dims), so
  the model or host is a config change plus a re-embed. Queries carry Qwen3's instruction prefix;
  documents carry none. If the Spark is down, `embed` exits 1 and catches up next night, and `search`
  falls back to full-text with a note.

### Schema

| Migration | Table / column | Holds |
|---|---|---|
| `0003_episodes.sql` | `episodes` | session, ask turn (unique), seq, prev episode, ask and final text, first/last turn seq, times, project, turn/call/correction counts |
| | `episode_subagents` | subagent session → episode |
| | `episode_builds` | per top-level session: fingerprint, built_at |
| `0004_episode_search.sql` | `episodes.search` | tsvector (english): ask (A), final reply (B), the rest (C); GIN index |
| `0005_embeddings.sql` | `embeddings`, `episodes.embed_sha256` | (text_sha256, model) → halfvec(2048); HNSW cosine index |

**Migrations applied to the real DB before release are frozen** (Ryan, 2026-12-03): each task's human
Try it runs `bdongle db migrate` against `braindongle` from the branch; a fix after that is a new
migration, never an edit.

### Config additions

```toml
embed_url = "http://dgx.braindongle.com:8082/v1/"
embed_model = "Qwen3-Embedding-8B"
```

### Looking at it

- `bdongle episodes list [--session PREFIX] [--project P] [--since YYYY-MM-DD] [--corrected] [--limit N]`:
  `<id> <YYYY-MM-DD HH:MM> <source> <host> <project> <turns>t <calls>c [corrected] <ask, one line>`.
- `bdongle episodes show <id> [--full]`: the ask, the episode's turns and calls (as `bdongle show` prints
  them, corrections flagged), its subagents, the final reply, prev/next episode ids.
- `bdongle search "q" [--project] [--since] [--corrected] [--limit] [--text-only]`: one line per episode,
  like `episodes list`, plus which side matched (`text`, `vec`, `both`).
- `bdongle status`: `episodes <n> (<m> corrected), embedded <e>`.
- psql:

```sql
select id, started_at, project, corrections, left(ask_text, 80) from episodes order by started_at desc limit 20;
select project, count(*), sum((corrections > 0)::int) as corrected from episodes group by 1 order by 2 desc;
select count(*) filter (where embed_sha256 is null) as waiting, count(*) from episodes;
select id, ts_rank_cd(search, q) from episodes, websearch_to_tsquery('english', 'ENOSPC nix') q where search @@ q order by 2 desc limit 10;
```

**Before EP-03 (human):** `psql braindongle_test -c '\dx'` must list `vector` (the NixOS config creates it; apply it, or
`sudo -u postgres psql -d braindongle_test -c 'create extension if not exists vector'`). pgvector types live in `public`,
so code and migrations name them `public.halfvec`.

## Out of scope

Lessons, the reflector and summaries (M3); the MCP server and hooks (M4); shell history (atuin) in episodes;
detecting chat pushback; grouping several messages into one task; chunked vectors over tool output;
a reranker; changing parsers or records.

## Decisions

- An episode is one real message of Ryan's through the agent's last reply before his next one, linked in
  order (Ryan, 2026-12-03). Grouping into tasks needs an LLM and waits for M3.
- Hybrid search: one vector per episode over ask + final reply, full-text over the whole episode
  (Ryan, 2026-12-03). Chunked tool-output vectors are noise for topic search.
- Embeddings run on the Spark with Qwen3-Embedding-8B via vLLM (`--runner pooling`,
  `--hf-overrides '{"is_matryoshka": true}'`), 2048 dims, `truncate_prompt_tokens` 8192 per request (the server's per-item cap): quality first, CPU would take hours per backfill
  (Ryan, 2026-12-03; P-1203-models-are-chosen-for-quality-first, pending). Ryan set the server up outside this repo; live at `http://dgx.braindongle.com:8082/v1` since 2026-12-03, about 5,300 tokens/s, shared with the chat model (run backfills off-hours).
- Atuin stays out of episodes in M2 (Ryan, 2026-12-03).
- M2 ends at the `bdongle search` CLI; MCP is its own milestone (Ryan, 2026-12-03).
- Demo order: episodes on real data, then full-text search, then vectors, then nightly wiring (Ryan,
  2026-12-03; P-1202-show-real-data-on-this-box-first).
- Migrations applied early to the real DB are frozen (Ryan, 2026-12-03;
  P-1203-migrations-applied-to-the-real-db-are-frozen, pending).
- Inspection: `episodes list/show`, `search`, `status`, the psql above (P-1202-every-store-gets-a-cli-view-and-psql-queries).

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| EP-01 | Episodes: build, list, show | — | `episodes build` then `episodes list` on the real DB; check boundaries by eye |
| EP-02 | Full-text `bdongle search` | EP-01 | `search "ENOSPC"` on the real DB finds the episode with that error |
| EP-03 | `bdongle embed` against the Spark | EP-01 | `embed` on the real DB; `status` shows embedded counts |
| EP-04 | Hybrid search (text + vectors) | EP-02, EP-03 | `search` by topic finds episodes with no shared words |
| EP-05 | Nightly wiring and the embedding-behind alert | EP-03 | `nix flake check`; after release, the night builds and embeds |

EP-02 and EP-03 can run in parallel once EP-01 merges (disjoint files; migrations numbered up front).
EP-03's real Try it needs the Spark embedder up. Nothing is plumbing-only.

**After the epic lands (human-run):** release PR develop → main; in `~/code/nixos` set
`services.bdongle-ingest.embedUrl` and `embedModel`; rebuild; watch one night.

## Open questions

- Whether `english` stemming hurts exact code-string search; switch the C weight to `simple` if so (Ryan, after EP-02).
- Embedding quality on Ryan's data: judge with a handful of real queries after EP-04; the gold set is M3 (Ryan).
- How M3 decides an episode is "done" for task grouping (M3 plan).
- `vector_search` never uses `embeddings_hnsw_idx` (its tie-break sort keys keep the planner off it); the exact scan is
  ~30 ms at 6,000 episodes. Revisit past tens of thousands: sort by distance alone in a subquery, or drop the index (EP-04).
- Quoted phrases past ~16,383 words into an episode never match (Postgres caps tsvector positions; single words
  still match). Accepted in EP-02; revisit if phrase search over long tool output matters (Ryan).

## Epic branch

`epic-m2-episodes`, cut from `develop` after this spec PR merges.
