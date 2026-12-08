# Lesson quality: count sightings honestly, judge the evidence

## Goal

A lesson goes live only on evidence that means what "three sightings" says. Today a lesson goes live on three
supporting episodes, and one long session can supply all three: of the 10 live lessons on 2026-12-07, 4 repo lessons
came from a single session each, and 2 global lessons drew all their evidence from one repo. When this plan is done:
a sighting counts by session and day, a global lesson needs evidence from two repos (or Ryan's word that it applies
everywhere), a judge checks each evidence episode really shows the rule before promotion, and the live set has been
requalified against the new bar. This comes before the M4 session-start hooks are switched on, so agents get only
lessons worth serving.

## Approach

```
reflect ─▶ merge (lessons.apply) ─▶ evidence ─┐
                                              ▼
            bar: ≥3 support episodes, ≥2 sessions, ≥2 local days
                 global: ≥2 repos, or a judged "Ryan said everywhere"
                 (evidence the judge rejected never counts)
                                              │
     judge off ─▶ promote inside apply, as today
     judge on  ─▶ dream's promotion pass: judge the unjudged evidence of
                  candidates at the bar, then promote those still at it
```

- **The bar** (`lessons.qualifies`): one function, pure SQL, used by `apply`'s reinforce, by the dream's promotion
  pass and by `requalify`. Sessions are `episodes.session_id`; days are `episodes.started_at` in the box's local
  zone; repos are distinct non-null `episodes.project` through `reflect.repo_name`. It says why a lesson fails
  (`2 sessions`, `1 day`, `1 repo`), and `lessons list`/`show` print the counts.
- **Requalify** (`bdongle lessons requalify [--apply]`): lists every live lesson the bar fails, with the reason;
  `--apply` moves them back to candidate with a `demote` event. Hand-edited lessons (which includes hand promotion,
  `lessons edit --status live`) are never touched.
- **The judge** (`judge.py`): one inkling call per (lesson, episode) pair, JSON schema `judge` with `shows` (bool),
  `says_everywhere` (bool) and a one-line `why`. The episode is shown as the reflector sees it (ask, tool calls, final
  reply, next message, in `reflect._block` blocks). A verdict is stored on the `lesson_evidence` row
  (`verdict` `shown`/`rejected`, `everywhere`, `why`, `judged_at`, `judge_model`). A rejected row stays and is listed;
  it no longer counts.
- **Scoring the judge** (`bdongle judge score`): on the gold set, each labeled lesson paired with its own episode
  (should be yes) and with another labeled episode chosen by a fixed seed (should be no). Prints yes-accuracy,
  no-accuracy and the misses. No bar is built in: Ryan reads the score and sets `judge = true` in config.
- **Judge on in dream**: with `judge = true`, `apply` no longer promotes; the dream runs a promotion pass after filing
  the remember queue and before the episode loop (the loop stops at `until` most nights during the backfill, so the
  pass cannot sit after it). Lessons that reached the count bar the night before are judged and promoted at the start
  of the next night. A Spark error leaves the lesson waiting for the next night. With the judge on, `requalify` judges
  live lessons' unjudged evidence before it decides.

## Schema

- Migration `0016_evidence_verdict.sql`: `lesson_evidence` gains `verdict text check (verdict in ('shown',
  'rejected'))` (null = not judged), `everywhere boolean`, `why text`, `judged_at timestamptz`, `judge_model text`.
- Migration `0017_demote_event.sql`: `lesson_events.action` check adds `demote` (the 0015 pattern).

## Looking at it

- `bdongle lessons list`: each line ends `(+3/-0, 2 sessions, 2 days, 1 repo)`.
- `bdongle lessons show <id>`: the counts (LQ-01), and each evidence line marked `✓`/`✗ <why>` once judged (LQ-04).
- `bdongle lessons requalify`: dry run, then `--apply`.
- `bdongle judge score [--misses]`, and `bdongle judge lesson <id>` to judge one lesson's evidence by hand.

## Out of scope

- Outcome counting from the served log (ACE/ExpeL helpful-harmful counters): needs the M4 hooks on. Next plan.
- Contradicts affecting promotion: shown only.
- Reflector prompt changes, a condition/action/exception rule format, decay.
- Remember-filed lessons: unchanged (they add no evidence and never promote).

## Decisions

- A sighting is a session on its own day: ≥3 support episodes, ≥2 sessions, ≥2 local days.
  P-1207-a-sighting-is-a-session-on-its-own-day (pending), refining P-1204-lessons-go-live-on-three-sightings.
- Global needs two repos or Ryan's word: P-1207-global-needs-two-repos-or-ryan-s-word (pending). Until the judge is
  on, only the two-repo path exists.
- The judge runs at promotion only, not on every support (Spark budget), as inkling yes/no.
- A judge "no" is marked, never deleted: P-1207-a-judge-no-is-marked-never-deleted (pending).
- The judge is off until Ryan scores it on gold and turns it on: P-1207-the-judge-runs-only-after-ryan-checks-it
  (pending).
- Live lessons that fail the new bar are requalified (back to candidate), not grandfathered; hand edits stay.
- Contradicts are shown, not used: rule of three (P-1204 rule-of-three preference).
- Research behind these: OpenClaw dreaming's multi-day and distinct-query gates; MiniCheck-style one-claim,
  one-source checking (arXiv 2404.10774) with the paraphrase warning of arXiv 2501.14883; TellOnce's scope-from-the-
  user's-words (arXiv 2606.13174).

## Tasks

| id | title | depends on | try it once merged |
|---|---|---|---|
| LQ-01 | Promotion counts sessions, days and repos | — | `lessons list` shows the counts; a reinforce in one session no longer promotes |
| LQ-02 | `bdongle lessons requalify` | LQ-01 | dry run on real data lists the live lessons that fail, with reasons |
| LQ-03 | The evidence judge, `judge lesson` and `judge score` | — | `judge score` prints yes/no accuracy on gold |
| LQ-04 | Dream judges evidence before promotion | LQ-02, LQ-03 | `judge = true`, `dream --limit 0` judges and promotes; `lessons show` marks evidence |

LQ-03 runs beside LQ-01 and LQ-02. None is plumbing-only.

## After the epic lands

- Ryan runs `bdongle lessons requalify`, then `--apply`.
- Ryan runs `bdongle judge score --misses`, decides the bar, and sets `judge = true` (the nixos tab adds the config
  key after release).

## Open questions

- Whether contradicts should block promotion (Ryan, after a few show up in `lessons show`).
- Outcome counting from the served log (next plan, after hooks).

## Epic branch

`epic-lesson-quality`, cut from `develop` after this spec merges.
