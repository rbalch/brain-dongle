---
adr-id: ADR-0006
status: proposed
date: 2026-12-17
components: [decisions, dream, serve]
tags: [codex, approvals]
decision-makers: [Ryan Balch]
related-adrs: [ADR-0004, ADR-0005]
supersedes: []
superseded-by: []
---

# ADR-0006 · Learn when to ask while Codex handles approvals

## Context

The observation hook can classify a command without answering whether
Ryan would delegate it. Asking Ryan to approve every request costs time
and still gives us no reliable way to tell a fresh click from a cached
answer. The [Codex approval path](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/approvals.rs#L600-L629)
calls the hook before the configured reviewer. Reordering hooks cannot put
our tool after Auto-review.

## Decision

Use the stock clients and existing collectors. Let Ryan tag actions and
compare prompt versions in a separate terminal. Keep each example linked
to its original evidence. Show what the tool reported and what Ryan would
delegate as different facts. Keep the prompt drafts, answers and results
outside the live policy and grant paths.

## Alternatives and consequences

- Asking Ryan to review every live request interrupts work. Sample a few
  saved actions at a time and keep the rest for later.
- Reusing an operational approval label for practice can suspend a rule
  when Ryan changes his answer. Separate practice tags cost storage but
  let him experiment freely.
- Putting the model in the request path would add a dependency to each
  agent. A separate terminal can lag behind the archive and still let
  Ryan correct predictions while he works.
- Automatically rewriting prompts or training weights would make it
  harder to tell which change helped. Compare one deliberate edit on
  identical cases before adding either.

This phase measures simulated outcomes on a selected sample. It cannot
promise fewer live prompts. Later work can use this evidence to judge
whether delegation is worth pursuing.
