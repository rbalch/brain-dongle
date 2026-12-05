---
id: P-1203-global-scope-is-explicit
title: "Global scope is explicit."
date: '2026-12-03'
---
- **P-1203-global-scope-is-explicit: Global scope is explicit.** A lesson applies everywhere only when something
  sets `global` on purpose. A scoped lesson (`repo`, `language`, `org`) with a missing, empty or non-text place is
  rejected, never quietly widened to global. The stored null place belongs to `global` alone, and only our code
  writes it. Ryan's ruling on DR-02's triage (2026-12-03), which reversed DR-02's "empty value becomes global".
