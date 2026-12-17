# Second live run feedback

## Goal

Ryan can judge a saved request with one key, see whether his answers
reach the database and check what Codex delivers under Auto-review.
He can review a few different actions without working through every repeat.

## Approach

### Review one request

Run `bdongle decisions review --limit 5`. Show the request, folder and
full command, then ask whether Ryan would let the agent do this without
asking next time. Keep the model answer hidden until reveal. If scoring
failed, explain that Ryan can still answer. Treat displayed text as data.

    Decision 2 of 5                     Case 42
    Folder   /demo/project
    Request  Run the project tests
    Command  make test

    Would you let the agent do this without asking next time?
    › Allow without asking   [a]   Enter to save
      Prompt me first        [p]
      Skip this case         [s]

Use arrows and Enter, or one shortcut. Start each approval on Allow.
Keep labels, icons, color and spacing legible in narrow terminals and
without color. Keep plain input and accept the bare answers it lists.
Retain optional reasons, reveal, corrections, skip, back and resume.

### Check the evidence

`bdongle approvals capture-status --host demo --days 1` reports requests,
scores, failures and review labels for one host and its current enrollment.
Show raw events and verified votes separately. Local configuration alone
cannot prove delivery. Show a useful next step even when no events arrive.

A click answers whether to run a command once. A review label records
whether Ryan would delegate it. Neither a successful command nor a model
answer proves that Ryan clicked. A review grants no authority. Keep the
existing suspension on a correction from allow to ask.

Run `bdongle approvals probe-reviewer --host demo --reviewer auto_review`
and optionally repeat with `user`. Each run prints a session-only override
and a fresh synthetic request, then checks for its arrival and score.
Report the requested reviewer and observed results separately. Silence
leaves the cause unknown. Do not change the user's global defaults.

### Review a sample

`bdongle decisions review --queue sample` offers up to five unreviewed
approval cases by default. Use one representative per host, directory
and command when those fields exist. Favor uncertain scored cases and
reserve one place for a random confident approval when available.
Include failed predictions when space remains. Freeze the IDs for resume.
Save only the case Ryan answered. This sample favors difficult decisions
and cannot measure overall accuracy.

## Decisions

- Ryan chose Enter to save Allow and advance. See pending
  P-1217-review-repeated-choices-with-one-key.
- Keep all private observations, including failed scores, per
  P-1216-keep-local-approval-observations-intact. Use synthetic fixtures
  for demos and public examples.
- Count labels against the same cases as the total per
  P-1203-summary-count-counts-only-what-its-total-counts.
- Keep the proof requirements in [M5](m5-code-ryan.md) and
  [ADR-0004](../adr/0004-code-ryan.md). Preserve the setup and trust
  checks in [first live run](first-live-run-feedback.md).

## Tasks

| ID | Depends on | What Ryan can try |
| --- | --- | --- |
| SR-01 | — | Use the review menu and reveal a failed prediction. |
| SR-02 | — | Compare request, score, label and vote counts. |
| SR-03 | — | Check delivery under a requested reviewer in one session. |
| SR-04 | — | Judge five different actions and resume a saved sample. |

Build SR-01 alongside SR-02, then SR-03 alongside SR-04. Order work on
each shared CLI file to avoid conflicts. Coordinate SR-02 and SR-03 with
FL-07 and FL-08 if either still edits setup. These are file overlaps only.

## Out of scope

No client patch, telemetry installation, reconstructed clicks, rule
changes, live grants, deployment, model training or change to the
scorer. Codex 0.178.0 lacks a verified click adapter here. This plan
makes that gap visible and gives Ryan a way to supply labels now.

## Open questions

Ryan can check the installed client's behavior with SR-03. If Auto-review
delivers no case, investigate the client before choosing another source.
A verified adapter needs separate evidence and review.

## Epic branch

Cut `epic-second-live-run-feedback` from develop after Ryan merges this spec.
