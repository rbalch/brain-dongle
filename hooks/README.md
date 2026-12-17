# Agent hooks

Scripts an agent tool runs at session start to ask the braindongle server (`bdongle serve`) for lessons.

- `claude-session-start.sh`: Claude Code SessionStart hook. Reads the hook JSON on stdin, posts it to
  `/prime?tool=claude`, and prints the reply (`hookSpecificOutput.additionalContext`) for Claude to add to context.
  It exits 0 in every case, so a down server never blocks a session.
- `codex-session-start.sh`: the Codex SessionStart hook. The same as the Claude one with `tool=codex`; it reads the
  git remote of its own working directory.
- `pi/braindongle.ts`: a pi extension. On `session_start` it posts to `/prime?tool=pi`; on every
  `before_agent_start` it appends the returned text to the system prompt. Failures are silent.

## Claude Code

Add to `~/.claude/settings.json`:

    {
      "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "bash /path/claude-session-start.sh", "timeout": 5}]}]
      }
    }

Claude Code sets `CLAUDE_PROJECT_DIR` for hooks; the script reads the git remote of that directory (the current
directory when it is unset). The token goes to curl through a file descriptor, so it never shows in `ps`.

## Codex

Add a second entry beside any existing SessionStart hooks in `~/.codex/hooks.json`:

    {
      "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "bash /path/codex-session-start.sh", "timeout": 5}]}]
      }
    }

Codex asks you to trust a new hook: approve it with `/hooks`. The git remote comes from the hook's working
directory, which should be the session's (unverified until run in a real session).

## pi

Copy or symlink the extension, then start pi:

    ln -s /path/hooks/pi/braindongle.ts ~/.pi/agent/extensions/braindongle.ts

It needs only Node's standard library. `BDONGLE_URL` and `BDONGLE_TOKEN_FILE` work as below.

## Token and URL

- The token file is `~/.config/bdongle/token` (override with `BDONGLE_TOKEN_FILE`). Mode 600, one line, the same
  value as `serve_token` in the server's secrets file. With no file the hook does nothing.
- The server URL is `http://brain-dongle:8765` (override with `BDONGLE_URL`, for example `http://localhost:8765`
  through a tunnel).

## Codex approval observations

Use this only on an enrolled personal host running the local Codex CLI. Keep the sandbox and managed
policy in place. Bash `PreToolUse` and `PermissionRequest` leave the normal prompt in control.
`PermissionRequest` sends the ordinary observation. When evidence collection is on, `PreToolUse`
also sends the Bash call ID and context. Both ignore the transcript and discard the server reply.
The same event ID survives a delivery retry.

1. On brain-dongle, run `bdongle db migrate`. Enable `services.bdongle-ingest.approvals` on NixOS
   or set `approvals_enabled = true` in the server TOML. Configure `decision_url` and `decision_model`.
   Reach the local model through an authenticated tunnel to a loopback listener or verified HTTPS.
2. On brain-dongle, run `bdongle approvals enroll --host demo`. Confirm the host and file path.
   Copy only the issued file to the personal host over authenticated SSH. Keep its directory mode 0700
   and the file mode 0600. Use `--credential-file` to choose a different absolute path.
3. On the personal host, use a verified HTTPS origin or a numeric loopback address. For a remote
   daemon, use an authenticated SSH forwarding session to its loopback listener. Point both ends at
   the intended ports. Plain LAN HTTP cannot carry approval observations.
4. From the trusted bdongle installation on the personal host, run
   `bdongle approvals setup --host demo --client codex --url http://127.0.0.1:8765`.
   Merge the printed entries into the user hook config. Keep `approvals_reviewer = "user"` where
   managed policy allows, and trust the exact commands in `/hooks`. The supplied
   `codex-approval.sh` wrapper can also invoke the same hook using the printed environment settings.
5. Send a synthetic Bash permission request from the project as described below. On brain-dongle,
   run `bdongle approvals trust --host demo --project /path/on/demo` and compare the Git common
   directory and normalized origin shown before confirming. Then run
   `bdongle approvals mode observe --host demo --project /path/on/demo`. Trust follows linked
   worktrees with that same Git common directory and origin. A new clone has a different identity.
   Future live approval could let changed project scripts run with the command's privileges.
6. Run `bdongle approvals doctor --host demo --reviewer user` on brain-dongle after you have seen
   the normal user prompt. Pass the hook URL with `--url` if different from the default.
   Doctor reports the last authenticated request, your report of the fallback and whether click evidence
   is available. This release leaves decisions with the reviewer.

Keep the separate approval credential out of the SessionStart token file, repository files and
command arguments. The server master bearer stays on its existing routes. Keep full observations
in private Postgres and the local model. To revoke the host and its project trust, run
`bdongle approvals remove --host demo` on brain-dongle and follow the printed file and hook cleanup.

### Optional post-release Codex check

Use a temporary personal Git repo with a synthetic origin. Install the user hooks, open the repo
in local Codex, and have it request permission for a harmless synthetic Bash command such as
`printf '%s\n' synthetic-observation`. Use a request that the current sandbox already requires
you to review. Check that the normal prompt still appears. Confirm in
`bdongle decisions list --kind approval` and `bdongle decisions show ID` that the enrolled host,
execution directory and exact command appear and the prediction abstains. Repeat from a linked
worktree after trusting the first one. Check that stopping the tunnel leaves the prompt in control.

The local Bash directory field follows the
[Codex 0.178.0 input builder](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/hooks/src/events/permission_request.rs).
Use local CLI sessions for this check. Remote execution can report the local hook directory,
so it cannot establish the command's execution path. The check confirms observation only.

### Local decision evidence probe

The filter reads the Codex CLI 0.178.0 decision event format. This version emits a session ID, call ID,
decision, source and time. The event omits the turn and action, and Codex logs a final resolution
that can include a policy recheck. The service keeps those events as unverified evidence. Keep
observation and manual labeling available. A cached session approval, timeout, cancellation,
hook or automatic reviewer contributes no vote.

1. On brain-dongle, run the migration and set `services.bdongle-ingest.approvalClickEvidence = true`
   alongside `services.bdongle-ingest.approvals = true`. For direct TOML configuration, set
   `approval_click_evidence = true`. This uses the same daemon and enrollment.
2. Run `bdongle approvals setup --host demo --client codex --click-evidence` on the enrolled personal host.
   Start its printed `approvals telemetry` command before launching Codex. Merge the printed
   `[otel]` settings into an isolated test configuration for the probe. The exporter sends batches to
   the loopback filter. The filter keeps only fields from shell decisions, discards the batch,
   and authenticates to brain-dongle with the separate host credential. Exports run in batches, so
   their arrival can lag the approval. Leave prompt logging off.
3. Repeat the harmless permission request above, choose the single-use approval, then repeat and
   refuse it. Check that Codex reports the normal prompt each time. Run
   `bdongle approvals doctor --host demo --reviewer user` on brain-dongle.
   If decision events arrived for 0.178.0, expect `Click evidence: unavailable (unproven client fields)`.
   With no event, expect `missing decision evidence`. For another version, expect
   `unsupported client version` when a decision in the known wire format arrives.
4. Stop the filter and remove the temporary OTLP settings when the probe ends. The filter does not
   write telemetry to disk. Keep its loopback port local.

Use `bdongle approvals test --host demo --fixture human-clicks` to check the matcher with complete
synthetic evidence. The fixture uses a separate namespace and rolls back its writes. For a count of
received evidence without private commands or IDs, query Postgres:

```sql
select host, kind, count(*)
from approval_click_events
where namespace = 'live'
group by host, kind
order by host, kind;
```

These counts show source events. Doctor reports whether the client can support click verification.
See the [pinned Codex decision event source](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/otel/src/events/session_telemetry.rs#L1276-L1304)
and [approval resolution source](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/core/src/tools/approvals.rs#L626-L651).

### Live approval readiness

Codex 0.178.0 stays in observe mode. Its request and telemetry fields do not prove
local Bash permission scope, a unique human click, or the actual manual fallback.
Keep `approvals_reviewer = "user"` where managed policy permits and verify the
prompt in Codex. The hook produces no decision on unsupported paths.

For a future verified Codex adapter, run the approval daemon through HTTPS or
numeric loopback. Set `approvalsLive` and `approvalDgxTunnel` only when
`decisionUrl` points to a numeric loopback listener that you forward to DGX over
authenticated SSH. Both settings default to off. Keep daemon and enrollment
credentials in their private files. Use the operator CLI to confirm trust,
activate a scored policy, and opt in each project with `approvals mode live`.
Use `approvals mode observe` for a project or `approvals disable --all` for all
projects. Both retain observation. A project remote change clears live mode.

`bdongle approvals test --host demo --fixture fourth-request` exercises synthetic
clicks in a temporary database schema. It rolls back the schema and leaves
enrolled projects and rules alone.
