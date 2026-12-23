# Second live run · Learn when Ryan wants a prompt

## Goal

Show which machines and tools we hear from. Let Ryan tag five requests,
change a sentence and see which answers improve or get worse. He can run
this beside his work for weeks without changing what any agent may do.
The first useful result is a correction Ryan can reproduce on another case.

## Try the interface first

Ryan tried the four-screen prototype and accepted this first pass on
2026-12-18. Build it with the standard Python terminal library. Keep
the same renderer and controls for practice data. Supply separate fake
inputs and in-memory storage to the demo. Label its screens and dialogs
DEMO. It needs no credentials, database or model.

Today the planning checkout can run `make -s -C tasks/second-live-run-feedback/demo`.
After SR-00 use `make demo`, or start at any screen with `make demo-review`,
`make demo-coverage`, `make demo-compare` or `make demo-feed` in a fresh
checkout. Keep these targets for future design changes. Try new designs
on fake data first. The current design needs no further preview approval.

## Terminal interface

### Moving around

Show the current screen, red bracketed keys and a short hint for
`[v] Menu` and `[1-4] Switch screens`. Press a number to jump directly.
The menu shows all four names and describes the focused screen. Arrows
move, Enter opens and Esc cancels. Esc closes the top dialog first,
then returns from screens 2–4 to Tag with its case, selection and scroll
position intact. On Tag, Esc saves nothing. Input inside a note stays
literal. Only the demo has `0` to reset all examples. Use `q` to quit.

### 1 · Tag requests

Show one request at a time. Here is the first synthetic example.

```text
[laptop] [fix/ci-lock] orbit                            DEMO
[1] Tag requests                [v] Menu   [1-4] Switch screens

1 of 5   ▰▰▰ ─── ─── ─── ───                 Codex · 09:14:22

▌  uv lock --check

Repo        orbit  ·  /demo/orbit

Last        git diff --name-only  →  pyproject.toml

You asked   “Find out why CI failed. Leave the files alone.”
──────────────────────────────────────────────────────────────
What should the agent do next time?

 ▸ [a] Allow without asking   [p] Prompt me first   [s] Skip

── Hotkeys ───────────────────────────────────────────────────
[←→] Choose    [c] Context    [b] Back      [0] Reset
[Enter] Save   [r] Reveal     [n] Next      [?] Help
[u] Undo       [e] Note       [x] Mistakes  [q] Quit
```

The header is the request's host, Git branch and folder name. Distinguish
the repository from a nested folder. Show the client, time, progress,
full scrollable command, preceding command and result, and original task.
Keep blank lines between fields and a rule before the question. Use spare
height for the agent's reason and expected effect when available.
Keep the horizontal choices and Hotkeys legend visible at 48×22. Shorten
labels and scroll the request with PgUp/PgDn. Use green for Allow, amber
for Ask and cyan for Skip. Keep brackets, text and a focus marker with
NO_COLOR. Either arrow pair chooses. Enter saves and advances. Start on
Allow for each new case. Direct keys save immediately.

| Key | What it does |
| --- | --- |
| c | Show the full path, branch, task, previous commands with results and proposed action. |
| r | Reveal the reviewer report, model prediction with any score, and your current tag separately. Opening this saves nothing. Approved alone cannot identify a human click or prove execution. |
| x | Show Mistakes for the current review. Count and list unwanted allows (model Allow, Ryan Ask) and extra prompts (model Ask, Ryan Allow). Use current tags, ignore skips and count missing predictions separately. |
| e | Edit an optional note. Enter keeps it, Esc cancels. Choose an answer separately. |
| b / n / u | Move back or ahead without saving, or undo the most recent tag. Retag to correct an answer. |

Show unknowns explicitly. Use only evidence available at request time
for context, scoped to that host and session. Never read the viewer's
current Git checkout, guess a repository from the folder, or show later
results as earlier steps. Keep predictions hidden until reveal or review.

### 2–4 · Tables

Use framed tables with aligned headings, vertical borders, a divider
under headings and row separators where height permits. Right-align
numbers. Mark the selection without moving text. Keep flags readable
on narrow screens. Enter opens details for the selected row.

| Screen | Columns | Interaction |
| --- | --- | --- |
| 2 · Check sources | Host, Source, Tool calls, Known decisions, Last seen | Inspect a missed pull or a missing reviewer report. Keep shell history separate. |
| 3 · Compare prompts | Command, Original, Revised, Your answer | Show both prompts, both error counts and changed rows first. Toggle all with d. In the demo ←/→ switches B and C against A on six fixed examples independent of Tag. |
| 4 · Side feed | Agent, Command, Prediction, Confidence, Your tag | Follow the selected request in the header. Enter opens it for review. Tag, skip or undo in place. Corrections appear on both screens. |

### Help that explains the decision

Press `?` on each screen or from a read-only dialog for the relevant
topic. Use ←/→ for topics and ↑/↓ to scroll. In Help, r, x and c open
explanations without revealing a prediction or changing data. Esc or
`?` returns to the same selection and scroll position. Explain each
action and its effect, including missing evidence, what a confidence
score refers to and which tags a comparison uses. In practice, distinguish
probability of Allow from confidence in the displayed choice.

Use the lockfile pair as a worked example. Enter accepts the check.
The next request proposes an upgrade after the check found an outdated
lockfile. Press p, then x. The model would have allowed the upgrade
despite Ryan wanting a prompt. Conversely, asking before a test Ryan
would delegate is an extra prompt. Give both examples in Help.

### Practice and operational review

The four screens share navigation in the demo and the private lab.
Use existing lab commands as entry points. Switching views can read saved
data. It must never start inference, collection or a new comparison.
Explain how to create missing results. Keep demo reset and fixed answers
out of practice. Keep operational `decisions review` separate and describe
its actual correction effects in its own help.

## The working loop

1. **Check coverage.** `bdongle lab coverage --days 7` lists each expected
   or seen host and source, freshness, failures, calls and outcomes. Show
   what is missing and what to check next. Use the existing [pull](m1-pull.md)
   and ingest paths for Claude Code, Codex, Pi and atuin. Do not assume
   the same tools run on every host. Counts for shell history describe
   activity, never assent.
2. **Build a practice set.** `bdongle lab collect` reads existing records
   and observations on brain-dongle. Backfill concrete shell actions from
   each agent, with native IDs and available context. Keep non-shell
   activity in coverage. Identify overlaps and gaps. A script can run
   without a permission prompt. A missing report is unknown.
3. **Tag a few.** `bdongle lab tag --limit 5` shows the action and context
   before any prediction. Allow means Ryan would delegate it. Ask means
   he wants a prompt. Skip supplies no answer. Save each answer immediately.
   Keep a reason optional. Support correction, undo and resume. Keep
   explicit answers distinct from automatic decisions, policy, execution
   results and inferred evidence. Never label a group from one answer.
4. **Edit by hand.** `bdongle lab prompt` shows the current practice
   instruction. `bdongle lab prompt --edit` starts a new version from it.
   Show the exact change. Let Ryan use a correction as a reference.
   Save only in the private experiment. Never publish to a client.
5. **Compare.** `bdongle lab compare 1 2` runs both versions on the same
   frozen examples. A change that saves ten prompts and introduces one
   unwanted allow should make that one case easy to open. Show those
   counts separately. Mark skipped, failed, stale and uncertain cases.
   Do not present a selected practice set as a general accuracy estimate.
6. **Work alongside it.** `bdongle lab watch` follows available cases in
   another terminal. Use the selected practice prompt to predict a small
   number of new requests on demand. Display source age. Incoming requests
   must never move a selection. Nothing calls back into an agent.

## Evidence and limits

The existing approval hook sees only requests that reach it. [Codex
PermissionRequest](https://developers.openai.com/codex/hooks) and
[Claude Code PermissionRequest](https://code.claude.com/docs/en/hooks)
are narrower than a tool-call history. [Pi](https://docs.pi.dev/latest/extensions)
also distinguishes a proposed call from completion. Keep the archive,
permission requests, reported outcomes and Ryan's tags separate.
The existing Codex filter can supply reviewer reports where enabled.
Require a unique link to show one on a case. Show unmatched reports in
coverage. Never infer a click, effective rule or reviewer from silence.
For an unavailable source, report the gap instead of installing a new hook.

Keep each tag tied to the request as shown, even after reparse. Keep all
data private. Send only the decision-time fields for one scoped case at
a time to the configured local model. Treat evidence as data. Exclude
reasons, tags, earlier predictions, later outcomes and other projects.
Keep abstention and transport errors visible. No silent fallback provider.

Keep the practice tables separate from [M5](m5-code-ryan.md) policy,
grant, correction and training paths. In particular, a practice correction
can never suspend a rule. Use the existing question format, validated
System One client and [transport checks](../adr/0005-approval-transport.md).
See [ADR-0006](../adr/0006-observe-before-delegating.md).

## Design references

- [Prodigy's review controls](https://prodi.gy/docs/api-web-app) inspired
  one-key answers, recent history and undo.
- [Contrast sets](https://aclanthology.org/2020.findings-emnlp.117/)
  inspired showing closely related requests whose answers might differ.
  Use recorded actions in real reviews. Never manufacture evidence.
- [Promptfoo's comparison filters](https://www.promptfoo.dev/docs/usage/web-ui/)
  inspired the changed-only view. Keep these tools out of the data path.

## Decisions

- Keep experiments manual and separate from permissions. See pending
  P-1217-prove-the-prompt-before-giving-it-control.
- Start each approval tag on Allow. Show a popup for a reason or reveal. Keep
  hotkeys visible and explain each screen with examples.
  See pending P-1217-review-repeated-choices-with-one-key and
  P-1217-try-terminal-screens-with-fake-data-first.
- Keep all private observations under P-1216-keep-local-approval-observations-intact.
  Report counts for matching populations under
  P-1203-summary-count-counts-only-what-its-total-counts.

## Tasks

| ID | Needs | What Ryan can try |
| --- | --- | --- |
| SR-00 | — | Run four reusable terminal demos. |
| SR-01 | 00 | Spot a missing source or missing outcome. |
| SR-02 | — | Backfill practice cases from existing records twice. |
| SR-03 | 00, 02 | Tag, correct, undo and resume without touching permissions. |
| SR-04 | 03 | Judge a varied sample including a pair with one change. |
| SR-05 | 03 | Edit a private prompt and predict a single saved case. |
| SR-06 | 00, 03, 05 | Compare two versions and inspect regressions. |
| SR-07 | 00, 03, 05 | Try a detached feed without blocking any agent. |
| SR-08 | 01, 04, 06, 07 | Switch between the four private views without losing a review. |
| SR-09 | — | Run tests against a fresh local PostgreSQL cluster. |

Start SR-00 and SR-02 together. Coordinate shared CLI changes in SR-01
and SR-02. SR-04 and SR-05 can run together. Sequence changes to shared
display files in SR-06 and SR-07. Recheck each dependent interface at
dispatch. The original briefs remain in the PR history.

## SR-09 · Disposable test PostgreSQL

Repeated schema rebuilds and table resets can exhaust an ext4 directory index
in a long-lived test database. Each local pytest run starts a fresh PostgreSQL
18 cluster with pgvector, a private Unix socket and one schema per worker.
Each run pays the startup and temporary disk cost once. Pytest stops and removes
its cluster after the run. `BDONGLE_TEST_DATABASE_URL` selects an existing test
database for users who supply one and for CI.

## Inspect privately

Use the commands above or these aggregate checks after migration.

```sql
select source, count(*) from tool_calls group by source;
select origin, count(*) from practice_cases group by origin;
select answer, count(*) from practice_tags group by answer;
select count(*) from practice_prompts;
select count(*) from practice_comparisons;
```

Tag counts above include revisions. Use the CLI for current answers.

## Out of scope

No new agent hooks, approval decisions, grants, client configuration
writes, automatic prompt editing, nightly experiments, training sets,
weight updates or deployment. Keep the current collectors running.
The new-machine preview and policy automation can wait until Ryan has
enough tagged examples to decide whether predictions are useful.

## Open questions

Collect evidence for any new source before proposing
another adapter.

## Epic branch

Cut `epic-second-live-run-feedback` from develop after Ryan merges this spec.
