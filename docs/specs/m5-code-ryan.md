# M5 · Code-Ryan

**TL;DR** Record how Ryan answers Codex approval prompts on his personal hosts. Review mistakes together.
In trusted projects, three matching clicks can let the fourth request run. Use System One to screen dreams
and test whether memory helps predict Ryan's choices. Build datasets now. Prove local LoRA training and
NVFP4 serving later, by hand, before automating either.

[Command reference and walkthrough](../code-ryan-cli.md) · [ADR-0004](../adr/0004-code-ryan.md)

## Goal

Ryan can inspect a request, its prediction, his answer and the evidence for a rule. He can correct any
of them, replay a policy and see both missed lessons and mistaken approvals. M5 succeeds when he can
review real cases, verify the fourth request and revoke it, compare dreams on his labels, and reproduce
a private training set. A working LoRA is a later milestone.

## Approval flow

1. **Observe first.** A trusted user-level Codex `PermissionRequest` hook for Bash on each enrolled personal
   host calls `POST /approve` on the existing `bdongle serve`. Keep the sandbox and managed policy. Set
   the fallback reviewer to `user` where allowed. In observe mode always return no decision. A request
   Codex already permits does not reach the hook. Never infer an approval from execution.
2. **Identify the request.** Bind a fresh request ID to the authenticated host, session, turn, actual cwd,
   command and time. Pair a unique `PreToolUse` call ID with the matching permission request and
   `codex.tool_decision` event. The permission hook itself lacks a call ID. Verify the join against the
   installed CLI before enabling it. A missing or ambiguous match stays unknown. Never join by time alone.
   Filter unrelated telemetry at the host. Keep only decision fields. Never send a transcript to the hook.
   Deliver click events as they happen so a fourth request in this session can use the first three.
   Handle concurrent votes atomically. A late event never reopens a revoked grant.
3. **Count real clicks.** Count three distinct single-use human approvals for a matching action since the
   last refusal. One session suffices. Deduplicate retries. Never count a hook, reviewer, remembered grant,
   timeout, inferred choice, or model prediction as a click. A human refusal suspends the rule and clears
   its count. Three fresh approvals can restore eligibility after a refusal. An explicit revoke persists
   until Ryan grants the action again. Show the evidence and affected scope.
4. **Match narrowly.** Ryan enrolls each host and trusts each project explicitly. Verify linked worktrees
   against the enrolled Git common directory and canonical remote. Keep the same relative working directory
   for builds and tests. Compare parsed literal commands, including flags, across edits and branches.
   Changed project scripts can run with the approved command's privileges. State this at trust time.
   Use separate grants for separate hosts. Never trust a repo name, an agent's description or a repo file.
5. **Group GitHub operations.** For supported `gh pr` forms, vary the numeric PR within the same verified
   owner/repo, operation, target branch class and effect-changing options. Keep view, edit and merge separate.
   Verify current target and PR head before a merge. Require a matching head guard. Keep the head value
   specific to each PR while checking the same operation across PRs. Preserve project limits
   on who may merge and where. In brain-dongle, Ryan alone merges landing and release PRs. Unsupported
   syntax, missing target facts, shell composition, substitutions, redirects and unknown permissions go to Ryan.
6. **Decide.** A direct grant takes effect immediately. Three votes activate a matching rule for the next
   request. Both make the request eligible for System One under the live policy. Only allow when all fixed
   checks pass, the current policy's required answers pass their thresholds and the server records the
   decision. Treat descriptions, state and retrieved text as untrusted data. Use P(yes) for yes,
   never top confidence alone. Rules cannot override managed policy or
   grant permanent Codex prefixes. No, uncertainty, stale identity, untrusted transport, another tool,
   unavailable service or invalid reply returns **no decision**, never a denial. Preserve stricter controls.
   Recheck revocation before replying. A later correction flags the old prediction and suspends its rule.

Host enrollment binds credentials to a host over loopback or an authenticated encrypted link. Protect
the approval service's DGX connection with an authenticated tunnel. Never trust an unsigned LAN reply
for a live grant. Keep grant, trust, policy and deployment changes on the operator CLI outside agent
tools and writable checkouts.
Never give a hook permission to change policy. Verify the exact Codex version's request fields, human
events and fallback with synthetic probes. Where they cannot prove the action or scope, keep observation
and manual labeling available. See the [hook contract](https://developers.openai.com/codex/hooks/),
[decision source](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/approvals.rs#L994-L1006)
and [session cache](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/sandboxing.rs#L84-L125).

## What we keep

Use the existing local Postgres database. Keep original decision events and Ryan's labels through rebuilds.
Append corrections with a link to the earlier row. Use native source IDs plus host and event type for
idempotence. A replay adds predictions under its own run ID and never executes a command or grants access.

| Records | What Ryan can recover |
|---|---|
| `decision_events`, `decision_cases` | Source, time, scope, kind, state as known then, question, options, raw evidence references and stable event IDs |
| `decision_predictions`, `decision_policies` | Model revision, prompt and policy versions, retrieved evidence, probabilities, latency, errors and actual route |
| `decision_labels`, `approval_rules` | Reviewed answers and corrections, matching votes, scope and suspension history |
| `training_examples`, `training_sets` | Rebuildable examples, source and label versions, exclusions, split membership, cutoff and content hashes |

Record an observation even if the human answer never arrives. Store verified clicks as events. A reviewed
answer describes what Ryan would delegate. It can correct a prediction but cannot itself grant access.
Freeze the order of cases for each review so new cases cannot shift the saved position.

Reuse old evidence by reference. Keep new events private and backed up with Postgres. Keep full approval observations in private Postgres and send them to the local model, including credentials
in submitted commands and descriptions. Keep the service bearer credential out of observations. Exclude credentials
from logs and exports. Restrict
retrieval by project and client. Keep client facts, identifiers and project decisions out of shared weights.
Only share reviewed, general coding behavior. A corrected label invalidates dependent examples for future
runs. Preserve old manifests and flag affected scores. Keep real data, adapters and reports out of git.

## Dream and evaluate

- Use a separate configurable HTTP client for `/v1/systemone` and `/health`. Batch related questions in
  accuracy mode. Validate answer types, option keys, probability ranges and totals, score order and model.
  Respect the deployed limits of 32,767 tokens per read, 256 options and 512 questions. Never silently
  truncate. Give approvals a short configurable deadline. A failed screen falls back to Inkling.
- Compare `none / remember / pushback` with Inkling on the same fixed human labels. Show recall for
  pushback and all durable lessons, disagreements, latency and missed lessons. Only skip a confident
  `none` after Ryan enables a scored policy. Inkling still writes lessons and reasons. Keep explicit
  remembers, edits, promotion rules and the evidence judge intact.
- Ask System One about support, contradiction, scope and relationships to nearby lessons. Compare with
  the existing judge and merge decisions in review. Keep these votes advisory. Join served lessons to
  later opportunities, use, correction and override by host, tool, session and time. Record the lesson
  revision at delivery. Show unknowns separately when evidence or an earlier revision is missing.
- Nightly, extract proposed choices from planning, reviews, accepted recommendations and earlier episodes
  across tools. Link evidence, hide the outcome from the input, distinguish inference from human choices,
  and queue uncertain cases. Keep a random audit sample of confident approvals. Group repeat misses and
  suggest prompt edits. Only Ryan publishes policy changes. Keep the current time window, yield to live
  requests and resume cleanly. Report changed counts in the existing recap without commands or client data.
- Compare stock, stock with policy, and stock with policy plus prior in-scope experience. Later add
  Code-Ryan alone and with policy plus memory. Freeze the same cases, questions and cutoff. Keep sessions
  and duplicate cases together, use earlier data for training, separate validation for tuning and newer
  unseen decisions for testing. Exclude groups spanning periods. Cases used to tune prompts cannot become
  final tests. Withhold related examples and later lessons. Show counts by task,
  false approvals, prompts saved, abstentions, missing outcomes and calibration. Report simulated results
  separately from observed ones. Lack of a complaint never proves an automatic approval correct.

## Decisions

- One coding domain. Keep neutral evidence and derive separate Decision and Inkling examples. Each base
  needs its own adapter. Start with Decision. See pending `P-1216-start-with-one-code-ryan-adapter-per-base-model`.
- Three matching clicks govern approval eligibility only. Explicit grants work immediately. No change to
  lesson promotion. See pending `P-1216-three-matching-clicks-can-delegate-a-command`.
- Reuse the authenticated daemon and CLI views per `P-1207-agents-reach-braindongle-through-one-server`
  and `P-1202-every-store-gets-a-cli-view-and-psql-queries`. Score first per
  `P-1203-the-reflector-earns-trust-on-a-gold-set-first`. Keep nightly GPU work interruptible per
  `P-1203-nightly-gpu-jobs-yield-to-ryan`.
- Keep training local and Decision serving in NVFP4. See pending
  `P-1216-keep-training-local-and-serve-decision-in-nvfp4` and ADR-0004.

## Tasks in demo order

Review the draft briefs in the spec PR description or run `make tasks PLAN=tasks/m5-code-ryan` in
the root checkout and open the corresponding files in `tasks/m5-code-ryan/`. The listing reports
dependencies only. Implementation waits for approval and merge.

Each row names what Ryan can try after the task lands. All features start off. Ship config, NixOS options, help
and synthetic failure tests with the feature they control.

| ID | Needs | Demo |
|---|---|---|
| CR-01 | — | Check DGX health and score one synthetic approval through the native API. |
| CR-02 | 01 | Record an observation through the authenticated route and inspect it in Postgres and the CLI. |
| CR-03 | 02 | Enroll a personal host, verify a worktree and see a real Codex request pass through. |
| CR-04 | 03 | Prove which clicks count, including cached, repeated and concurrent requests. |
| CR-05 | 02 | Review a case together, correct a label, resume and see the history. |
| CR-06 | 04, 05 | Watch a build or test rule form across worktrees, grant it directly and revoke it. |
| CR-07 | 06 | Group GitHub PRs by action and target, then check that protected targets still prompt. |
| CR-08 | 05 | Edit prompts, replay a frozen set, compare memory and publish or roll back a policy. |
| CR-09 | 07, 08 | Enable live approvals per project, demonstrate the fourth request, then disable and audit. |
| CR-10 | 08 | Compare screens on the gold set and opt into nightly screening with Inkling fallback. |
| CR-11 | 10 | Inspect evidence and merge disagreements without changing lesson state. |
| CR-12 | 05 | Inspect served lesson outcomes, including an unknown session and a missed opportunity. |
| CR-13 | 05, 08 | Extract and review past choices with evidence and a time cutoff. |
| CR-14 | 09, 11, 12, 13 | Run one night twice, inspect the review queue, counts and private recap preview. |
| CR-15 | 13 | Build, inspect and verify disjoint Decision and Inkling datasets after redaction. |
| CR-16 | 15 | Compare frozen scores and inspect a local training readiness report. |

After CR-08, CR-10 and CR-13 both edit the decisions CLI, so serialize those changes.
CR-07 and CR-08 can run together once their dependencies land. CR-12 and CR-09 can also
run together. Check the briefs for shared files before dispatch. Use small landing PRs.

## Later work and open questions

After recording and dreaming work, Ryan and the planner will review a small manual Spark trial. Prove
BF16 training, NVFP4 conversion, service recovery and serving quality before scheduling jobs or replacing
weights. The [later command contract](../code-ryan-cli.md#later-training-and-deployment) describes those
operations. No GPU code, cloud export, new model deployment, new MCP tool, or automated training in M5.
Ryan sets per-question thresholds after seeing validation results. The builder must show which Codex paths
provide reliable click evidence. Unsupported paths stay manual.

**Epic branch** `epic-m5-code-ryan` after the spec PR lands on `develop`.
