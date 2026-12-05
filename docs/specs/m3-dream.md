# M3 dream: the reflector writes lessons

Planned 2026-12-03. Builds layer 4 of the brainstorm (`raw → records → episodes → lessons → training
examples`) on the M2 episodes. Lesson rules come from `/home/ryan/code/braindongle/docs/decisions.md`
(*Lessons*) and the grill log rounds 13–16.

## Goal

Each night a local model on the DGX Spark reads the new episodes and turns the times Ryan corrected an agent
into **lessons**: a one-line rule, a kind (fact / decision / preference / behavior / workflow), a scope, and
links to the episodes that support or contradict it. A correction that matches an existing lesson
strengthens it rather than adding a copy, so braindongle can count **repeat corrections**, the
headline metric. Before the reflector runs nightly, Ryan labels a gold set of about 50 real episodes and the
reflector is scored against it. Ryan reads lessons with `bdongle lessons`, edits or kills them, and gets a Slack
recap on nights they change. Done = a gold-set score Ryan accepts, a backfill over every episode, and one
night where new episodes produce lessons and a recap without help.

## Approach

```
episodes (M2)
  │                                                    DGX Spark, inkling-2-mini (:8081, OpenAI chat API)
  ├─ pass 1 (every episode with corrections = 0) ───▶ "did Ryan's next message push back, or did this ask
  │    ask + final reply + Ryan's next message          say remember this?"  → signal none|pushback|remember
  ├─ pass 2 (signal ≠ none, or corrections > 0) ────▶ "is this a correction; what is the lesson?"
  │    ask, calls (denied/interrupted marked),          → is_correction, lesson, kind, scope
  │    final reply, next message                     reflections (episode, model, prompt version)
  └─ pass 3 (pass 2 found a lesson) ────────────────▶ rule embedded (Qwen3, :8082), 5 nearest lessons →
                                                        new | reinforce | narrow | replace
                                                      lessons, lesson_evidence, lesson_events
gold set: bdongle label (Ryan) ─▶ gold_labels ─▶ bdongle label score ─▶ reflector_scores
nightly: bdongle-dream 04:30, stops at 07:00, waits while anyone else uses the Spark ─▶ bdongle recap ─▶ Slack
```

- **Ready episodes.** An episode is ready for reflection when the session has a next episode (Ryan's next
  message exists) or the episode ended more than 24 h ago (the session is over). Pass 1 needs that next
  message.
- **Two passes, then a merge.** Code-flagged episodes (`corrections > 0`, from M1's denied and interrupted
  calls) skip pass 1. Every other ready episode gets the cheap pass 1. Pass 2 runs on flagged episodes and on
  pass-1 hits. Pass 3 only runs when pass 2 wrote a lesson. Every pass asks for JSON through
  `response_format: json_schema`. Inkling always reasons first: about 6 s per pass-1 call, and about
  45 tokens/s in total with 8 in flight (measured 2026-12-03).
- **Results are keyed by model and prompt version.** A `reflections` row is unique per `(episode, model,
  prompt_version)`. Changing the prompt (`reflect.PROMPT_VERSION`) or the model makes every episode unreflected
  again for that pair, and the gold score is how a change is judged.
- **Merge (pass 3).** The proposed rule is embedded with the M2 embedder and compared with the 5 nearest
  lessons of any status. The model picks one of four actions:
  - `new`: add a lesson.
  - `reinforce <id>`: add supporting evidence. This may promote a candidate to live; a killed lesson stays
    killed.
  - `narrow <id>`: the two conflict, so the old lesson's scope shrinks and the new one is added.
  - `replace <id>`: facts and decisions only; the old lesson becomes `replaced`, and the new one links back
    to it.

  A lesson Ryan has edited is never rewritten, narrowed or replaced. A conflicting rule is added as a new
  candidate instead.
- **Promotion.** New lessons start as candidates. The third supporting episode makes one live. Ryan promotes,
  edits or kills by hand (`lessons edit`, `lessons kill`). Nothing serves lessons until M4, so "live" is a label
  for now.
- **Repeat correction.** A correction episode is a repeat when its lesson already had supporting evidence
  from an earlier episode in another session. The rate is repeats / corrections over a window.
- **GPU.** `dream` runs 8 requests at a time. Before each request it reads vLLM's `/metrics`
  (`vllm:num_requests_running`); while that is above its own in-flight count, someone else is using the
  Spark, so it waits. It stops at `--until`, and the next night resumes where this one stopped. The first
  backfill (about 3,400 episodes, 6–7 GPU hours) spreads over about three nights.
- **Model config.** `llm_url` and `llm_model` (OpenAI chat API) are set together, like `embed_url` and
  `embed_model`. `dream` and the merge also need the embedder.

### Schema

Migrations are numbered up front. Each task owns its own, and once one is applied to the real DB it is
frozen.

| Migration | Task | Tables |
|---|---|---|
| `0006_gold.sql` | DR-01 | `gold_sample` (episode, stratum, position), `gold_labels` (episode, is_correction, lesson, kind, labeled_at) |
| `0007_reflections.sql` | DR-02 | `reflections` (episode, model, prompt_version; signal, is_correction, lesson, kind, scope, why) |
| `0008_reflector_scores.sql` | DR-03 | `reflector_scores` (one row per `label score` run) |
| `0009_lessons.sql` | DR-04 | `lessons`, `lesson_evidence`, `lesson_events` |
| `0010_dream_runs.sql` | DR-06 | `dream_runs` (started, finished, status, counts, error) |

The gold tables have no foreign key to `episodes`: labels are Ryan's work and must survive an episode
rebuild. A label whose episode is gone shows as missing. All new tables use primary keys, with no `unique`
constraints.

### Looking at it

- `bdongle label draw | label | label list | label score [--history]`
- `bdongle reflect <episode> [--dry-run] [--again] [--prompt]`
- `bdongle lessons list [--status] [--kind] | show <id> | edit <id> … | kill <id>`
- `bdongle dream [--until HH:MM] [--limit N] [--concurrency N]`
- `bdongle status` adds `reflected …` and `lessons …; repeat corrections 7d …`.
- `bdongle recap [--dry-run]` posts only when lessons changed.
- psql:

```sql
select status, kind, count(*) from lessons group by 1, 2 order by 1, 2;
select l.id, l.status, l.kind, l.rule, count(e.*) from lessons l left join lesson_evidence e on e.lesson_id = l.id
  group by l.id order by count(e.*) desc limit 20;
select signal, is_correction, count(*) from reflections group by 1, 2;
select * from lesson_events order by id desc limit 20;
select * from reflector_scores order by id desc limit 5;
```

## Out of scope

- Training examples (M5).
- Decay and demotion by pushback. Both need M4's log of which lessons each session was served.
- Serving lessons (the SessionStart hook and MCP, M4).
- Episode summaries and tags, and grouping episodes into tasks.
- A bigger reflector model.
- Atuin.
- Changing episodes, search or embeddings.

## Decisions

- **M3 is the lessons core.** It covers the gold set, the reflector, merging, the CLI, the nightly dream and
  the recap. Training examples and decay wait (Ryan, 2026-12-03).
- **The gold set comes first,** and the reflector is scored before it runs nightly (Ryan, 2026-12-03;
  P-1203-the-reflector-earns-trust-on-a-gold-set-first, pending).
- **The gold set is stratified:** about 20 code-flagged episodes, 15 whose next message looks like pushback
  and 15 random. It is drawn once and stored. Each label is y/n, plus a lesson line and a kind for a yes
  (Ryan, 2026-12-03).
- **The reflector is inkling-2-mini,** and a config change swaps it. The gold score decides whether a bigger
  model is needed (Ryan, 2026-12-03; P-1203-models-are-chosen-for-quality-first).
- **Every ready episode gets two passes,** not only the code-flagged 197. Chat pushback is the main signal
  (Ryan, 2026-12-03; grill R16).
- **A lesson goes live on its third supporting episode, and Ryan vetoes.** New lessons start as candidates, even
  for "remember this"; Ryan promotes, edits or kills by hand (Ryan, 2026-12-04;
  P-1204-lessons-go-live-on-three-sightings).
- **A hand edit is final.** The reflector adds evidence to an edited lesson but never rewrites it (grill
  R14).
- **The dream window is 04:30–07:00.** The job waits while anyone else uses the Spark and resumes the next
  night (Ryan, 2026-12-03; P-1203-nightly-gpu-jobs-yield-to-ryan, pending).
- **Slack gets a recap only on nights lessons change,** with the repeat-correction rate, and the rate is also
  in `status` (Ryan, 2026-12-03; P-1203-slack-stays-silent-when-all-is-well, updated).
- **Demo order:** gold set, reflector on one episode, score, lessons, then nightly wiring (Ryan, 2026-12-03;
  P-1202-show-real-data-on-this-box-first).
- **Inspection:** the commands and psql above (P-1202-every-store-gets-a-cli-view-and-psql-queries).

## Tasks

| Id | Title | Depends on | Try it after merge |
|---|---|---|---|
| DR-01 | Gold set: `bdongle label draw`, `label`, `label list` | — | draw on the real DB, label 3 episodes, `label list` |
| DR-02 | `bdongle reflect <episode>` on the Spark (passes 1 and 2) | — | `reflect` a known correction and a plain episode on the real DB |
| DR-03 | `bdongle label score` | DR-01, DR-02 | score the reflector on your labels |
| DR-04 | Lessons: merge (pass 3), `lessons list`, `lessons show` | DR-02 | `reflect` two episodes with the same correction; one lesson, two pieces of evidence |
| DR-05 | `lessons edit` and `lessons kill` | DR-04 | edit a lesson; reflect a conflicting episode; the edit holds |
| DR-06 | `bdongle dream`: batch, window, GPU yield, status lines | DR-04 | `dream --limit 50 --until <+15 min>`; `status` |
| DR-07 | `bdongle recap` and the `dream_behind` alert | DR-06 | `recap --dry-run` after a dream; `alert --dry-run` |
| DR-08 | NixOS dream timer and recap | DR-07 | `nix flake check`; the module renders the timer |
| DR-09 | Fix: a scoped lesson needs a place; only an explicit `global` applies everywhere | DR-02 | `reflect` an episode whose lesson names no place; it is refused |

- DR-01 and DR-02 can run in parallel.
- After DR-02, DR-04 can start. DR-03 starts once both DR-01 and DR-02 merge.
- DR-05 and DR-06 run in parallel after DR-04.
- No task is plumbing-only.
- The plan grew to eight tasks: the recap and the alert were split from the Nix wiring to keep each review
  small.

**After the epic lands (human-run):**

1. Open the release PR develop → main.
2. In `~/code/nixos`, set `services.bdongle-ingest.llmUrl` and `llmModel` (the embedder is already set).
3. Rebuild.
4. Watch about three nights of backfill, then one ordinary night.

## Open questions

- The lesson-match threshold for scoring (cosine 0.75) is a guess. Ryan judges it on the first score (DR-03).
- Whether inkling's gold score is good enough, or the reflector needs a bigger model (Ryan, after DR-03).
- How many lessons a night is too many for the recap. It caps at 30 lesson lines plus `… and <n> more`, because
  the first backfill nights could produce hundreds (Ryan, after the first week).
- Pass-1 cost: if the backfill is too slow, a regex prefilter for pass 1 is the fallback (Ryan, after DR-06).
- Type guards on untrusted fields (F-1202-untrusted-field-stored-without-a-type-guard, at three sightings) graduate
  through a shared field reader first (P-1203-type-guards-graduate-through-a-shared-helper). The draft is
  `tasks/m3-dream/fixes/DR-10-shared-field-reader.md`, held: it touches the M1 parsers and the Slack client, so
  Ryan confirms its scope before it runs.

## Epic branch

`epic-m3-dream`, cut from `develop` after this spec PR merges.
