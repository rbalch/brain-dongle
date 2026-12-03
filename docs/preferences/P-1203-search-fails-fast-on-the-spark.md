---
id: P-1203-search-fails-fast-on-the-spark
title: "Search fails fast on the Spark."
date: '2026-12-03'
---
- **P-1203-search-fails-fast-on-the-spark: Search fails fast on the Spark.** `bdongle search` gives its query
  embedding a 10 s timeout, not the nightly embed default of 120 s, and falls back to text results with a note on
  stderr. A hung Spark should cost a search a few seconds, not two minutes. Nightly jobs keep the long timeout.
  Other interactive Spark calls (a Slack reply backed by a model) are not settled by this: ask. From the EP-04
  critic answer, 2026-12-03.
