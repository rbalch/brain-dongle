#!/usr/bin/env bash
# The approval CLI emits only a verified, single-request PermissionRequest decision.
bdongle approvals hook 2>/dev/null || true
