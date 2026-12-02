---
id: H-1202-shared-test-database-races-between-checkouts
kind: harness
title: 'Shared test database races between checkouts'
date: '2026-12-02'
bin: null
---
### H-1202-shared-test-database-races-between-checkouts — Shared test database races between checkouts
- **Date:** 2026-12-02 (T-02, T-08)
- **Claim:** the `db` fixture drops and recreates schema `public` in the one `braindongle_test` DB, so builders and reviewers running tests at once break each other's runs (`schema "public" does not exist`, duplicate `pg_namespace` key).
- **Action:** soft — reviewers re-run and the orchestrator serialises DB-heavy reviews; ryan has no CREATEDB, so a per-run schema is the likely fix.
