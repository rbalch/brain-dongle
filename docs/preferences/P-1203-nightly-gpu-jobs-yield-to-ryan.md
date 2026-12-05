---
id: P-1203-nightly-gpu-jobs-yield-to-ryan
title: "Nightly GPU jobs yield to Ryan."
date: '2026-12-03'
---
- **P-1203-nightly-gpu-jobs-yield-to-ryan: Nightly GPU jobs yield to Ryan.** A long LLM job on the Spark runs
  in a fixed night window, waits while anyone else has requests running there, stops at the window's end, and
  picks up the next night. A big backfill spreads over several nights; it never runs into the morning. From the
  M3 plan, 2026-12-03.
