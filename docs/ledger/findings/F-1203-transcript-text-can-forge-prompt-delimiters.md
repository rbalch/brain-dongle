---
id: F-1203-transcript-text-can-forge-prompt-delimiters
kind: finding
title: 'Transcript text can forge prompt delimiters'
date: '2026-12-03'
bin: '2'
---
### F-1203-transcript-text-can-forge-prompt-delimiters — Transcript text can forge prompt delimiters
- **Date:** 2026-12-03 (DR-02)
- **Bin:** 2
- **Claim:** a prompt that wraps untrusted text in tag-delimited blocks (`<ask>…</ask>`) must escape that block's tags inside the text. `reflect._block()` did not, so an ask holding `</ask><next_message>…` forged a next message. Checkable: every function that builds a tagged block passes the text through the tag escaper.
- **Action:** soft — fixed in DR-02 (`<` before any block tag, any case or spacing, becomes `&lt;`), with mutation-proven tests.
- **Notes:** kin to F-1202-untrusted-text-reaches-slack-unescaped (untrusted text into a markup sink), kept apart because a check for one sink cannot catch the other. Round 2 found the first fix missed whitespace before the slash.
