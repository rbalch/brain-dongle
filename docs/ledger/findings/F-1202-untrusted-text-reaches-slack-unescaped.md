---
id: F-1202-untrusted-text-reaches-slack-unescaped
kind: finding
title: 'Untrusted text reaches Slack unescaped'
date: '2026-12-02'
bin: '2'
---
### F-1202-untrusted-text-reaches-slack-unescaped — Untrusted text reaches Slack unescaped
- **Date:** 2026-12-02 (PL-03)
- **Bin:** 2
- **Claim:** text from outside (ssh stderr, ingest errors) goes into the Slack `text` field after `alert.clean` but without escaping `<`, `>` and `&`, so `<!channel>` or `<url|label>` in it would render. Checkable: every string put into the webhook payload passes through one escape function.
- **Action:** soft — noted; the `ingest failed` line had it before PL-03, which adds a second source.
- **Notes:** first seen in the T-03 to T-10 triage (`docs/ledger/runs/2026-12-02-t-03-14-t-04-16-t-05-13-t-06-11-t-07-12-t-10-15-triage.md`), left there as bin 3 and not logged. Moved to bin 2 here because one escape function at the payload is checkable; that earlier sighting is counted in the PL-03 run.
