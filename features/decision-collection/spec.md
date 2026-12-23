# Review shell actions across machines

Ryan wants short feedback sessions that include unusual commands. The current
[practice collector](../../src/brain_dongle/practice_cases.py) handles direct
shell calls. Codex can also save JavaScript in a tool call named `exec`.
The outer call alone tells us neither what ran nor who approved it.

## First five minutes

1. Try `make demo` first. Include one synthetic wrapper alongside a plain
   command and show how to scroll, skip and undo. Let Ryan try this before
   building the real screen.
2. After release, check `bdongle lab coverage --days 7` for machines, gaps and
   cases available for review. Run `bdongle lab collect --dry-run --summary`
   to preview a backfill. Run `bdongle lab collect --summary` twice.
   With unchanged input, the second run adds zero cases.
3. Run `bdongle lab tag --limit 5`. Mix direct actions and whole wrappers.
   Allow means Ryan would delegate the action as shown. Ask means he wants
   a prompt. Skip leaves the case unanswered. Quit and use
   `bdongle lab tag --resume` to finish the same batch.
4. Check the candidate counts again. Keep review private. The existing
   `bdongle decisions review` labels operational requests separately.
   Neither a recorded success nor a practice answer proves a click.

## What reaches review

Use saved calls across hosts, including hosts without hooks. Preserve Claude
Code Bash, pi bash, direct Codex exec_command and shell_command, and the
existing handling of approval observations. Accept the corresponding
`functions.` names for direct Codex calls. Require nonblank command text.
Do not change the archive, require re-ingest or match clients by name alone.

For Codex `exec` and `functions.exec`, inspect the stored text as data.
An apparent call to `tools.exec_command(` or `tools.shell_command(` outside
comments and quoted prose is a sign of shell use. Handle whitespace around
the dot and opening parenthesis. A variable, several calls or a conditional
still gets one review for the **whole wrapper**. Even a literal call inside
JavaScript stays a wrapper. Never evaluate code, expand variables, split it
into votes, infer execution or attach a hook decision by matching text.
Count unrelated wrappers, broken input and unsupported forms separately from
reviewable actions. Document the limits of detection, including aliases.

For example, show the whole of this synthetic request under “Codex wrapper”.
Allow applies to both proposed steps together.

```js
const task = "lint"
await tools.exec_command({cmd: "make " + task})
await tools.exec_command({cmd: "make test"})
```

Keep the original text in the private case. Expose it via `lab show` as
`evidence.input.wrapper`, never as `command`. Use a distinct typed case.
Reject mixed, malformed or unknown kinds before hook linking, transport
setup, prediction writes and model calls. Never trust a type supplied in
archived arguments. Preserve existing direct cases. Escape terminal controls visibly,
allow scrolling through the entire snippet and mark unavailable context as
unknown. Show the host, client, time and any known folder and branch. Show
the kind before the user answers in Tag and Feed. Retain the existing keys,
notes, undo, help and restart behavior. The default varied sample of five
includes both kinds and more than one host when available. Keep recent
sampling available. Never move the active review during a refresh.

## Evidence and future training

Use one stable case per host, source, session and native call. Validate source
and host through the session, turn and file links. Keep client and project
boundaries. Pin the exact input, context available at the time, source IDs
and fingerprint. Exclude later output, predictions and tags from that input.
Preserve old IDs, answers and pending reviews. Report a changed input under
the same identity as a conflict. Keep prior evidence intact.

A current explicit Allow or Ask on a wrapper makes one **local training
candidate**. Preserve the reviewed snapshot and tag revision, including
correction history. Count the latest valid revision once. Skip creates no
label. Undo restores the previous answer or removes the candidate. Exclude
missing, conflicting or mismatched evidence until resolved. Make the list
rebuildable from local records. A candidate grants no right to export or act.

Exclude wrappers from all model requests, even explicit prediction, Feed,
comparison and retries. Exclude them before selecting a comparison limit.
Keep raw code out of other cases' context. Do not copy practice tags into
operational labels, grants or training sets. Decide on training and held-out
groups after inspecting counts. No prompt tuning, training, new hooks, live
approval changes or automatic question answering in this feature.

## Show gaps and refresh safely

Extend the existing coverage screen, text and JSON. For each agent and host,
add a `practice` object to the source row. Within the same call-time window,
report `direct`, `wrappers`, `other_wrappers`, `questions`, `unresolved`
and `other` as disjoint counts of linked calls. Keep undated and broken
links separate. Count Codex request_user_input and request_user_input_async
(including namespaced forms) and Claude AskUserQuestion calls once per call.
An acknowledgment supplies no answer. Keep replies, hook observations and
Atuin activity out of these totals. Show how many eligible archive calls
have a saved case, how many still need tags and how many have current wrapper
candidates (`wrapper_candidates`). Keep existing approval counts separate.

Keep manual catch-up. Default `services.bdongle-ingest.practiceCollect`
to true on enabled NixOS collectors, including upgrades. Honor an explicit
false. Document the added private storage and opt-out before upgrade.
After successful scheduled ingest and episode build, start a separate
local job for all sources. No changes on source machines. Reuse manual
collection. Leave the decision model and nightly extraction settings alone. A failed refresh must leave the ingest result and alerts intact.
Serialize overlapping runs. Recover on rerun after a missed or partial job,
including late arrivals. Process bounded batches and avoid per-case scans of all earlier
history. Test a large synthetic rerun with a late call and record memory,
runtime and whether the second run avoids rewriting earlier results.
No network, model or client calls. The scheduled job uses
`--summary` and logs counts and fixed failure reasons only, even on errors.
Omit paths, names, case IDs, command text and results. Preserve normal CLI
output without that flag. For successful summary runs print one line per
fixed counter, e.g. `new: 0`, with lowercase names and decimal counts. Dry runs leave all practice state unchanged.

## Verification

Run the Seshat examples with disposable PostgreSQL. Add regression tests for
Feed, direct prediction, comparisons, terminal escapes, client separation,
conflicts, overlapping jobs, recovery and the NixOS service. Use fake clients
to verify zero wrapper requests. Review both the tests and the privacy rules.
Keep the [earlier practice checks](../../tests/test_sr_collect.py) passing.
Add a new migration if needed. Measure backfill time privately after release.
Keep raw examples and private counts out of Git and CI.
