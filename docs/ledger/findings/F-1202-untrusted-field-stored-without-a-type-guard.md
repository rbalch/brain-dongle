---
id: F-1202-untrusted-field-stored-without-a-type-guard
kind: finding
title: 'Untrusted field stored without a type guard'
date: '2026-12-02'
bin: '2'
---
### F-1202-untrusted-field-stored-without-a-type-guard — Untrusted field stored without a type guard
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 2
- **Claim:** parsers pass `cwd` and `gitBranch` through without the `isinstance` guards other fields get, so a non-string value fails that file (claude) or is stored as-is (codex).
- **Action:** none — low likelihood, loud failure. One batch: one sighting.
- **Notes:** counted since SL-01 under the broader claim: a value from untrusted JSON is type-checked and fails loudly on a mismatch; it is never passed through raw, coerced with `str()`, or defaulted. Ryan chose a shared field-reading helper before any control (P-1203-type-guards-graduate-through-a-shared-helper).
