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

Use the stock client. Keep Auto-review available while the hook predicts
delegation and abstains. Where evidence permits, compare the reported
outcome with our prediction to find cases worth showing Ryan. Ask him to
judge a small sample, including confident predictions. His review labels
supply the answers for private overnight experiments. Show mistakes and
potential prompt savings before Ryan publishes any instruction.

## Alternatives and consequences

- Manual review on every request interrupts work without proving click
  identity. Keep it available for a short diagnostic session.
- A custom client could introduce an explicit handoff for uncertainty.
  Ryan prefers to keep stock Codex. A denial must still stop the action.
- Automatically publishing a suggestion would let a bad inference affect
  later work. Separate experiments preserve the existing approval boundary
  at the cost of a human publication step.

This phase can reduce the work of labeling cases. It cannot yet promise
fewer prompts than Auto-review alone. Counts from a selected review queue
describe that sample only. Keep the existing grant and revocation checks.
