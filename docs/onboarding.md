# Observe Codex command approvals

Run this from any directory:

```sh
bdongle approvals setup
```

Review the proposed changes and confirm them. The user-wide hooks send commands
and descriptions to the receiver and model; these may contain secrets and may
come from any project, before project trust. Setup keeps other hooks, including
SessionStart, and makes private backups when needed. It leaves the reviewer
setting and project trust unchanged. Use `/hooks` in Codex to review and trust
the hooks.

Installation finishes without a test. After your next normal permission
request, run `bdongle approvals setup --status` to check delivery and scoring.
The status view works outside Git and does not print the captured request.
A score does not prove that a human approved it.

To test now, enter a personal Git checkout with an origin and run
`bdongle approvals setup --verify`. Follow the instructions, one at a time.
When asked, start a fresh Codex session and use `/hooks`. Give Codex the shown
synthetic prompt. Setup waits for delivery and scoring; on timeout you can keep
waiting or finish and retry. Confirm project trust and observation separately
if you want them. A changed enrollment, project or settings, or a duplicate
request, requires a fresh test. Setup does not change existing live mode.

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
next to the credential (`HOST.token.probe.json` and `HOST.token.global.json`,
or the custom credential name with those suffixes). If setup changed the root `approvals_reviewer`
setting, restore its prior value from the private backup as needed. Stop any
optional telemetry filter and remove its exporter if you enabled it.
