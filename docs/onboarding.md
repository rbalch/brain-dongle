# Observe Codex command approvals

Start from the personal Git checkout you want to use. You still decide each
permission request. The hook cannot prove who clicked, so click proof and live
approval remain unavailable.

Run:

```sh
bdongle approvals setup
```

Review the host, Git directory, remote, model and proposed edits. The hook can
capture commands before project trust; commands and descriptions go to the
receiver and model and may contain secrets. Confirm the changes. Setup keeps
other hooks, including SessionStart, and creates private backups when needed.

When prompted, open a fresh Codex session in the same checkout using the
one-session reviewer override if policy allows:

```sh
codex -c 'approvals_reviewer="user"'
```

Use `/hooks` to review and trust both approval hooks. Give Codex the exact
synthetic prompt shown by setup. It asks for an elevated permission without a
first sandbox run. Check the UI yourself: report `user` only if you received
the permission prompt. Report `auto_review` or `unknown` otherwise. A report
is not proof of a click.

Return to setup and confirm the exact Git scope and observation separately.
Setup reports capture, the scored case, reviewer and observation readiness.
Scoring a request does not prove that a human approved it. If scoring is still
running, wait and retry setup; do not send the test again. User-wide hooks can
capture commands and descriptions, including secrets, before project trust.
A pending result exits nonzero. It keeps private probe state so a retry can
match the same request. Run `bdongle approvals setup` again after the request
arrives. A changed enrollment, Git identity or settings starts a new probe.
Setup does not change an existing live mode.

## Diagnosis and retry

Use `bdongle approvals setup --preview` to inspect checks without edits. A
receiver response of 401 means its route requires authentication; 404 can
mean the service is disabled or still has old settings. Check the service and
model settings, then retry. A reachable model does not prove scoring worked.
If no case arrives, check `/hooks`, the current checkout and whether Codex
actually asked for elevated permission. For a failed prediction, fix the model
connection and start a fresh probe after the settings change. Do not paste
private commands or credentials into reports.

For scripted or remote hosts, `bdongle approvals setup --print-only` prints
manual steps; see `bdongle approvals setup --help` for host, client and URL
options. `bdongle approvals doctor --host HOST` and `bdongle decisions status` provide
more detail. For remote enrollment and advanced telemetry, see the
[command reference](code-ryan-cli.md).

## Undo

Use `bdongle approvals remove --host HOST` to revoke the host and remove its
project trust. Follow its cleanup instructions for the credential and the two
approval hooks. Keep unrelated entries, including SessionStart. Remove the private probe sidecar
next to the credential (`HOST.token.probe.json`, or the custom credential name
with `.probe.json` appended). If setup changed the root `approvals_reviewer`
setting, restore its prior value from the private backup as needed. Stop any
optional telemetry filter and remove its exporter if you enabled it.
