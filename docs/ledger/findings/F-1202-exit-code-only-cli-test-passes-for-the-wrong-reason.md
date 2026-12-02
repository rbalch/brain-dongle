---
id: F-1202-exit-code-only-cli-test-passes-for-the-wrong-reason
kind: finding
title: 'Exit-code-only CLI test passes for the wrong reason'
date: '2026-12-02'
bin: '3'
---
### F-1202-exit-code-only-cli-test-passes-for-the-wrong-reason — Exit-code-only CLI test passes for the wrong reason
- **Date:** 2026-12-02 (T-08)
- **Bin:** 3
- **Claim:** an argparse-error test asserted only exit 2, which a missing subcommand also gives, so it passed at the red commit.
- **Action:** soft — the test now also checks the message.
