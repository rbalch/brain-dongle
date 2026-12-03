---
id: F-1203-new-database-prerequisite-set-up-locally-not-in-ci
kind: finding
title: 'New database prerequisite set up locally, not in CI'
date: '2026-12-03'
bin: '3'
---
### F-1203-new-database-prerequisite-set-up-locally-not-in-ci — New database prerequisite set up locally, not in CI
- **Date:** 2026-12-03 (EP-03)
- **Bin:** 3
- **Claim:** the plan named a human step to create the `vector` extension in the local `braindongle_test`, but not in CI's Postgres service, so every DB test errored at setup on the PR (`type "public.halfvec" does not exist`) while the box was green. Two reviewers and the gate passed locally.
- **Action:** soft — fixed in EP-03: CI uses `pgvector/pgvector:pg18` and creates the extension before the gate.
- **Notes:** a planning finding. Any plan that adds a database or system prerequisite should name where CI gets it.
