---
id: F-1202-test-cannot-fail-against-the-bug-it-names
kind: finding
title: 'Test cannot fail against the bug it names'
date: '2026-12-02'
bin: '3'
---
### F-1202-test-cannot-fail-against-the-bug-it-names — Test cannot fail against the bug it names
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 3
- **Claim:** a test passed with its fix removed: a timezone test whose data sat far from every threshold, and a redirect test whose stub recorded only POST while urllib follows with GET.
- **Action:** soft — both rewritten in T-10 and proven red by reverting the fix.
