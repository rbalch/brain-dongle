#!/usr/bin/env bash
# Observation-only Codex hook. The daemon reply never reaches the caller.
bdongle approvals hook 2>/dev/null >/dev/null || true
