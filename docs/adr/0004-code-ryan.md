---
adr-id: ADR-0004
status: proposed
date: 2026-12-16
components: [decisions, dream, serve, training]
tags: [codex, systemone, lora]
decision-makers: [Ryan Balch]
related-adrs: []
supersedes: []
superseded-by: []
---

# ADR-0004 · Learn coding decisions locally and keep NVFP4 serving

## Summary

Record choices once in Postgres. Use the same evidence to score prompts, retrieve past experience
and prepare separate training examples for Decision and Inkling. Keep one Code-Ryan adapter per
compatible base. Ship capture, review and dreaming first. Keep the existing NVFP4 service live.

## Context and decision drivers

Ryan wants fewer repeated permission prompts and a direct test of whether the model learns his choices.
Three individual approvals can occur in one session. A model's own answers cannot supply that evidence.
A [Codex permission hook](https://developers.openai.com/codex/hooks/) can return control to Ryan at the
usual prompt. An optional MCP call depends on the agent choosing to ask. We chose the hook and the
existing authenticated server. Missing or ambiguous evidence costs an extra prompt.

One coding adapter lets judgments about reviews, tool use and planning share evidence. Separate
adapters per task would require more training runs and enough examples for each. Keep separate task
scores so we can detect a loss in one area. No commitment to a second domain.

## Considered training options

- The local 4070 Ti SUPER has 16 GiB. The 8.49B BF16 parameters alone take about 15.8 GiB, before
  training state and activations. [NeMo's Decision recipe](https://docs.nvidia.com/nemo/automodel/nightly/recipes-e2e-examples/nemotron-3-5-decision)
  rejects quantized input. CPU offload would need its own test.
- Cloud GPUs could isolate training from live traffic. Ryan chose to keep the data and jobs at home.
- The Spark had about 33 GiB available with three services running during planning. Inkling used about
  45 GiB. These figures describe one reading. A training trial must measure peak use on the actual host.

## Decision outcome

Use the Spark in a supervised maintenance window. Check active traffic, memory and disk before starting.
If needed, stop only Inkling after confirming it was running. Keep Decision and embeddings available.
Record what changed before stopping anything. Arm recovery on the Spark itself before the stop.
Restore Inkling and check health on completion, cancellation, lost connection, timeout or reboot.
Block further jobs and alert Ryan if recovery fails. Never assume an idle GPU has free memory.

Train from the matching BF16 base and save the adapter separately. NVIDIA's
[served checkpoint](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Decision-8B-NVFP4) combines
NVFP4, FP8 and BF16. A merged BF16 export alone does not meet the serving requirement. Prove a tiny
synthetic run, conversion, isolated load, answer contract, memory, accuracy, latency and rollback
before automating upgrades. Compare the final served artifact against stock and the previous version.
If conversion lacks a supported path, keep using stock with prompts and memory. Retain the datasets.

## Consequences

The first release can improve decisions before training works. A pause delays Inkling jobs and a trial
may have to wait for free memory. Ryan retains control over trust, policy changes and model upgrades.
The later training spec must pin a working ARM64 toolchain, conversion method and measured resource
limits before it can promise a schedule.
