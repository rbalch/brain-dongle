---
id: P-1203-models-are-chosen-for-quality-first
title: "Models are chosen for quality first."
date: '2026-12-03'
---
- **P-1203-models-are-chosen-for-quality-first: Models are chosen for quality first.** When a plan picks a
  model (embedder, reflector), pick the best one for the job and run it where it is fast (the DGX Spark),
  rather than a smaller one that fits the CPU. Ryan will stand up servers for it. Keep code behind an
  OpenAI-compatible API so the model or host is a config change. From the M2 embedding answer, 2026-12-03.
