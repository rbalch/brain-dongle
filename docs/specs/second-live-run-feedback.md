# Second live run feedback

## Goal

Ryan can judge a saved request with one key, see whether his answers
reach the database and check what Codex delivers under Auto-review.
The goal is to interrupt Ryan only when he wants to decide. Start by
finding cases where a small change in context changes his answer, then
test a revised instruction overnight without changing permissions.

## Approach

### Try the interface first

Start with `make demo` on the SR-00 branch. It opens an interactive
terminal with fixed examples. It needs no database, model, network,
credentials or live config. Mark every screen as a demo. Keep changes
in memory and reset on restart. Preserve this command for later design
changes. Before connecting a new screen, let Ryan try it with fake data.
Record his feedback in its brief. Hold only that interface while he tries
it. A scripted walkthrough checks the keys. Ryan judges the design.

| Screen | What to try |
| --- | --- |
| 1 · Review | Compare a focused case with a queue beside it. Reveal the prediction or open a reason dialog. |
| 2 · Morning | Inspect a proposed change that would save two prompts but allow one action Ryan wanted to check. |
| 3 · New laptop | Compare Codex and Pi suggestions, inspect their sources and preview a selection. |

Use the project Python terminal library for the first demo. Borrow the
keyboard behavior, framed panels, popup dialogs and shortcut guide Ryan
liked in Usenaut. Keep data and actions separate from drawing the screen.
Connect the approved review display to the CLI in SR-01. The other two
scenes explore the design. The morning data comes from a fixed example
night and does not depend on what Ryan just selected.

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

### Learn when to ask

Codex runs commands its sandbox and rules permit. For ordinary shell
requests that need approval, [Codex 0.178.0 calls the hook first](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/approvals.rs#L600-L629).
If it abstains, [the configured reviewer decides](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/approvals.rs#L689-L707).
Keep Auto-review for routine work per [ADR-0006](../adr/0006-observe-before-delegating.md). A denial stops the action. The hook
cannot serve as a second opinion after a denial.

The first observation policy classifies the action without predicting
delegation. Add the stock delegation question in the same model call.
Keep abstaining. A good prediction alone gives no authority to run a
command. Keep old scores intact and label missing predictions unknown.

Check the optional local telemetry filter separately. When a unique
request match exists, show the reported reviewer decision on reveal.
A reported user event can come from a cache. Never count it as a verified
vote. Rank disagreements ahead of uncertain requests while keeping a
random check on confident predictions. A confident prediction can still
deserve review when the hook abstained. Keep a useful queue when evidence
is missing. Codex and brain-dongle can disagree without either being wrong
because a safety decision and Ryan’s preference answer different questions.

### What Ryan teaches us

Show disagreements first, including requests the automatic reviewer
declined. Also sample automatic approvals even when both models agree.
Hide both answers until Ryan decides or asks to reveal them. If the
source is unknown, say so. The same two keys work in all four cases.

| Reported by Codex | Ryan would delegate | Ryan wants a prompt |
| --- | --- | --- |
| Approved | Keep a positive example | Learn where automation went too far |
| Denied | Learn where Ryan would accept the action | Keep an example that needs review |

Ryan's answer teaches a preference for delegation. It cannot reverse a
denial. Wanting a prompt leaves the final yes or no open. Skips provide
no target. Preserve both agreements and disagreements for local learning.

The coding dataset currently selects coding cases only. Keep a separate
private approval dataset with both answers, revision history and links to
the original evidence. Keep reviewer outcomes out of the model input.
Group sessions and repeated actions together. Reserve later independent
groups for evaluation and flag corrected examples. Restrict use to the
original scope. No sharing of commands or export into general training.

### What a new machine should remember

Ryan wants a new personal machine or a different agent to start with
familiar choices. A review tells us what Ryan would delegate. A saved
rule shows what a tool currently permits or blocks. An automatic outcome
shows what its reviewer decided in one context. Keep these sources
distinct. Include agreements, denials, conflicting evidence and unknowns.
Use automation to find useful examples even before a human labels them.
Only explicit reviews provide the targets for this plan's training examples.

The permission hook misses actions that rules already allow. Zero requests
cannot tell us whether a rule worked. The new laptop demo shows a saved
rule separately from automatic decisions and human answers. Show the
action, arguments, scope, source and effect on the target tool. A familiar
version check, running project tests and publishing a package deserve
separate treatment even when all three use uv. A Codex prefix can match
extra arguments. The existing Pi extension supplies context at session
start. It does not install permission rules.

The longer-term goal is a command that shows useful settings from another
machine and lets Ryan apply them. Preserve explicit blocks, local trust,
project boundaries and revocations. Never transfer a grant by counting
automated approvals. Keep private commands, paths and client data local
to their original scope. This plan shows the interaction with fake data.
The real rule reader, cross-host transfer and configuration writer need
their own scope before implementation.

### What changes overnight

For example, Ryan might delegate a test run but want to see a release
request. Draft one narrow instruction from earlier reviews and their
reasons. Use only one trusted project and client at a time. Test stock
and revised questions against identical later requests. Hold out answers,
related sessions and duplicates. Reserve final tests for later evaluation.
If no independent examples exist, show what is missing. A fresh correction
may need more than one night before a comparison is possible.

Show the cases where the answer changes. Report simulated prompts saved
alongside false approvals, abstentions, coverage and errors. Keep the
trial separate from live rules. Ryan can use the existing policy editor,
replay and activation steps after review. This teaches brain-dongle from
Ryan's judgments. It does not update Codex's own reviewer.

Use the existing nightly switch and budget. See pending
P-1217-test-approval-changes-before-publishing and
P-1203-nightly-gpu-jobs-yield-to-ryan. Keep the original M5 conditions
for eventual delegation. The user fallback only becomes useful when
verified scope, fresh clicks or explicit grants, and a tested policy can
handle familiar requests. Check those separately before changing modes.

## Decisions

- Try reusable scenes before building the real interfaces. See pending
  P-1217-try-terminal-screens-with-fake-data-first.
- Keep rule history, automation and personal preferences distinguishable.
  See pending P-1217-carry-familiar-choices-across-tools.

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
| SR-00 | — | Try the three synthetic screens and choose a review layout. |
| SR-01 | 00 | Use the review menu and reveal a failed prediction. |
| SR-02 | — | Compare request, score, label and vote counts. |
| SR-03 | — | Check delivery under a requested reviewer in one session. |
| SR-04 | — | Judge five different actions and resume a saved sample. |
| SR-05 | — | Reveal a delegation prediction while the hook abstains. |
| SR-06 | — | Check reported reviewer outcomes through the local filter. |
| SR-07 | 04 | Judge disagreements and uncertain cases first. |
| SR-08 | — | Inspect a private proposal based on earlier reviews. |
| SR-09 | 08 | Compare stock and revised instructions on later cases. |
| SR-10 | 09 | See the last nightly trial and its result in status. |
| SR-11 | 09 | Check private training examples for both allow and ask. |

Start SR-00 first. Run SR-02 alongside it. Before SR-01, let Ryan try
the review demo and record his choice. Pair SR-05 with SR-03, then
SR-04 with SR-06. Before building the morning display, let Ryan try
the example report and record his feedback for SR-09 and SR-10.
Coordinate the approval CLI and onboarding edits with FL-07 and FL-08
if either still edits setup. These are file overlaps only.
Serialize edits to commands/decisions.py across SR-01, 04, 05, 07 and
08–11. SR-07 uses the existing event schema even without SR-06.

## Out of scope

No client patch, automatic telemetry installation, reconstructed clicks,
rule changes, live grants, deployment, weight updates or automatic policy
activation. Codex 0.178.0 lacks a verified click adapter here. This plan
makes that gap visible and gives Ryan a way to supply labels now.

## Open questions

Ryan will choose the review layout and report details after trying the
demos. A later design must settle which preferences can travel and how a
command should preview, apply, verify and undo tool-specific settings.

Ryan can check the installed client's behavior with SR-03. If Auto-review
delivers no case, investigate the client before choosing another source.
A verified adapter needs separate evidence and review.

## Epic branch

Cut `epic-second-live-run-feedback` from develop after Ryan merges this spec.
