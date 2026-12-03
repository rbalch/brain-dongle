---
id: P-1203-secrets-live-in-one-root-only-toml-file
title: "Secrets live in one root-only TOML file."
date: '2026-12-03'
---
- **P-1203-secrets-live-in-one-root-only-toml-file: Secrets live in one root-only TOML file.** Tokens go in
  `/etc/bdongle/secrets.toml` (root, 0600) with named keys, one file for Ryan to fill in and back up, not one
  bare file per token. systemd hands it to units with `LoadCredential`. TOML rather than YAML: the stdlib reads
  it and the config is TOML already. From the M1 Slack answer, 2026-12-03.
