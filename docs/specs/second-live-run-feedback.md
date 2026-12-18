# Second live run · Learn when Ryan wants a prompt

## Goal

Show which machines and tools we hear from. Let Ryan tag five requests,
change a sentence and see which answers improve or get worse. He can run
this beside his work for weeks without changing what any agent may do.
The first useful result is a correction Ryan can reproduce on another case.

## Try the interface first

Run `make demo` in the project shell. Choose a screen directly with
`make demo-review`, `make demo-coverage`, `make demo-compare` or
`make demo-feed`. Each opens the same keyboard interface on synthetic
data, including a missing host and a model failure. No database, service
or credentials. Press 0 to reset. Add new designs here before wiring
them to the application. Let Ryan try the screen and record his feedback
in the relevant brief. Hold only that interface until he has tried it.

| Screen | First experiment |
| --- | --- |
| 1 · Tag | Press Enter for Allow on `uv lock --check`. The next example changes one flag to `--upgrade`. Decide again. Press u to undo. |
| 2 · Sources | Inspect a missing pull, then a healthy transcript with no reviewer reports. |
| 3 · Replay | Switch between two proposed prompts. Show only changed answers. Inspect the one new mistake. |
| 4 · Feed | Open a case beside the main session, reveal the prediction and correct it. Nothing waits for Ryan. |

Start with Python's standard terminal library. Keep fake inputs and
storage separate from the display. Reuse the same controls for real data.
Keep a visible DEMO marker in the sketch and every dialog.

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
- Start each approval tag on Allow. Show a popup for a reason or reveal.
  See pending P-1217-review-repeated-choices-with-one-key and
  P-1217-try-terminal-screens-with-fake-data-first.
- Keep all private observations under P-1216-keep-local-approval-observations-intact.
  Report counts for matching populations under
  P-1203-summary-count-counts-only-what-its-total-counts.

## Tasks

| ID | Needs | What Ryan can try |
| --- | --- | --- |
| SR-00 | — | Run four reusable terminal demos. |
| SR-01 | — | Spot a missing source or missing outcome. |
| SR-02 | — | Backfill practice cases from existing records twice. |
| SR-03 | 00, 02 | Tag, correct, undo and resume without touching permissions. |
| SR-04 | 03 | Judge a varied sample including a pair with one change. |
| SR-05 | 02 | Edit a private prompt and predict a single saved case. |
| SR-06 | 00, 03, 05 | Compare two versions and inspect regressions. |
| SR-07 | 00, 03, 05 | Try a detached feed without blocking any agent. |

Start SR-00 and SR-01 together. Coordinate shared CLI changes in SR-01
and SR-02. SR-04 and SR-05 can run together. Sequence changes to shared
display files in SR-06 and SR-07. Recheck each dependent interface at
dispatch. The original briefs remain in the PR history.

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

Ryan can choose the layout and what to keep in the side panel after
trying the demo. Collect evidence for any new source before proposing
another adapter.

## Epic branch

Cut `epic-second-live-run-feedback` from develop after Ryan merges this spec.
