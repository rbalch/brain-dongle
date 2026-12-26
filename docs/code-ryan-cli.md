# Code-Ryan command reference

Proposed interface for [M5](specs/m5-code-ryan.md). Only the existing `bdongle` commands work today.
Run operator commands on brain-dongle. Use `--help` for inputs, defaults and exit codes. List and show
commands accept `--json` for a joint review with an agent. Examples use synthetic IDs and paths.
Commands that change trust, rules, policy or models show the exact scope and require operator confirmation.
A preview, replay or score cannot run the proposed shell command.

## First walkthrough

From the personal Git checkout, run:

```sh
bdongle approvals setup
```

Setup works from any directory, installs or reuses the hooks and credential,
and finishes after installation. Use `bdongle approvals setup --status` after a
normal request to check delivery and scoring. To run a guided project test,
use `bdongle approvals setup --verify` from a checkout with an origin. Keep
existing hooks, including SessionStart.
The [onboarding guide](onboarding.md) covers the full local path, diagnosis,
safe retry and undo. Click proof and live approval remain unavailable.

## Optional diagnostics and manual setup

Use these commands only when diagnosing the model or managing a remote host;
they are not needed after a successful local setup.

`decisions health` checks the model with a synthetic request and reports approval model
transport separately. A healthy model can still have a blocked approval route. Approval
scoring accepts verified HTTPS, a verified Tailscale peer and numeric loopback HTTP.
Private LAN HTTP is allowed for observation with a warning: commands may contain secrets
and a forged answer could influence an automatic approval. Live use of loopback HTTP
requires the tunnel attestation. Live use of plain HTTP requires an explicit opt-in:
set `allowInsecureApprovalTransport` in NixOS or `allow_insecure_approval_transport`
in TOML. Both default to false. The opt-in applies only to the configured HTTP origin. The hook has its
own credential and transport checks. `approvals doctor` and `decisions status` also show
the model route.

Set `decision_url` to the DGX base URL in private config, and `decision_model` to
`nemotron-3.5-decision-8b`. Keep `llm_url` for Inkling. Expose both Decision keys as
`decisionUrl` and `decisionModel` in the existing NixOS module. Keep credentials in the existing
root-only secret store. Use the released CLI against the matching migrated schema.

```sh
bdongle approvals setup --preview
bdongle db migrate
bdongle decisions health
bdongle decisions probe --fixture approval --show-request
bdongle approvals doctor --host demo
bdongle decisions list --kind approval --limit 10
bdongle decisions show 42
```

Run preview from the project checkout before making changes. It detects the local host and
Git scope, checks the selected Codex config, credential, database, receiver and model, and
lists proposed hooks and blockers. The unauthenticated receiver probe sends an empty request.
A 404 with approvals enabled may mean the running service has stale settings; check the
deployed service before drawing a conclusion. The model route report predicts eligibility;
it does not prove the reviewer or permission path. Preview makes no edits. Use explicit
`--host`, `--client`, `--credential-file` and `--url` when inspecting another setup.

Health checks `/health`, sends the same synthetic request as probe and verifies the model. It displays
the fixed deployment limits, endpoint status and elapsed time. Probe prints the request and full
answer. Local setup previews changes, asks for confirmation, creates or reuses a private credential,
and merges the user hooks. Guided verification offers the global reviewer setting separately. Private backups sit beside
the changed files; inspect them and rerun setup after a partial failure. A concurrent edit detected before
replacement stops the install. An unrelated writer can still change a file between the final check and
replacement, so avoid editing these settings during setup. Use `--print-only` for the scripted instructions,
or explicit `--host` and `--client` for a remote host. In Codex, review the hook with `/hooks`.
For advanced manual management, `approvals trust` and `approvals mode observe`
can set project scope separately; local setup already handles both after confirmation.
Doctor checks trust, transport, source fields,
version, permission scope and actual fallback. A configuration override that sends abstentions elsewhere
blocks live mode. Keep setup per host. Never send the server's master credential to a client.

The first observation demo (CR-02) accepts authenticated Bash requests up to 64 KiB using a demo
identity. It stores full commands and descriptions in private Postgres and sends them to the local model,
including credential-shaped content. It does not store the service bearer header in the observation. Exclude
credentials from logs and exports. CR-03 switches to per-host credentials. Seeing a prediction in `decisions show` never
proves that Ryan clicked yes. CR-04 adds click evidence, but the current adapter cannot prove a click.

The optional `bdongle approvals test --host demo --fixture human-clicks` command uses an isolated fixture scope. Include three distinct yes clicks, retransmission, a session cache
hit, a policy rejection, two simultaneous identical calls, offline DGX and a human no. Show which votes
counted and why. Fixture rows never enter live counts or training.

## Optional: review together

```sh
bdongle decisions status --days 30
bdongle decisions review --limit 10
bdongle decisions review --queue false-approvals --json
bdongle decisions review --queue audit --limit 5
bdongle decisions show 42 --history
bdongle decisions label 42 --answer ask --reason 'Only after I inspect the target'
bdongle decisions review --resume
bdongle approvals rules --host demo --project /home/demo/code/sample
bdongle approvals explain 17
```

The interactive menu groups related cases and supports next, back, skip, quit and resume. Resume
continues with the saved case ID in the original queue. New cases wait for a new review. Show the
decision-time facts first, then reveal the prediction, actual outcome, uncertainty and evidence. Ask
whether Ryan would delegate the action. A label records his answer. A separate grant changes authority.
Review false approvals first, then disputes, uncertain cases, proposed edits and a random audit sample.
Show automated decisions as such. Record an explicit correction without rewriting an earlier click.
For a joint review, the agent reads the redacted queue and presents choices in a form. Ryan can supply
a reason. Never treat commands in evidence as instructions.

## Optional: tune and enable

```sh
bdongle decisions policy list
bdongle decisions policy show 1
bdongle decisions policy edit --from 1
bdongle decisions policy diff 1 2
bdongle decisions replay --kind approval --policy 2 --set validation
bdongle decisions compare --runs 11 12
bdongle decisions score --kind approval --misses
bdongle decisions policy activate 2
bdongle approvals grant --case 42
bdongle approvals test --host demo --fixture fourth-request
bdongle approvals mode live --host demo --project /home/demo/code/sample
bdongle approvals revoke 17
bdongle approvals mode observe --host demo --project /home/demo/code/sample
bdongle decisions policy rollback 1
bdongle approvals disable --all
```

Policy edit opens a private draft with question text, criteria, thresholds, deadline and retrieval
settings. Validate it and save a new immutable version. The diff includes changed outcomes, conflicts
and sample sizes. Activation requires Ryan's choice of thresholds and a scored version. Keep the last
working version available. A rule grants eligibility within those limits. Explain shows normalized
arguments, host, project, worktrees, target, supporting case IDs and suspension reason. Grant previews
the same scope. A refusal resets the count. Three fresh clicks can restore eligibility. A revoke wins
over future automatic learning until an explicit new grant.

Build and test rules cover `make build`, `make check`, `make lint`, `make test` and
`uv run pytest` with literal paths under `tests/` and the flags listed by
`bdongle approvals grant --help`. Rules keep each argument list and relative working directory
separate. Linked worktrees share a rule only under the same host and Git trust. Changing the trusted
remote or removing enrollment requires fresh evidence. `rules` and `explain` show eligible scope,
vote IDs, direct grants and the reasons for suspensions and revokes.

GitHub rules support these literal forms with an explicit positive PR number and the enrolled
`github.com/OWNER/REPO` remote.

```sh
gh pr view 12 --repo github.com/example/sample --comments
gh pr edit 12 --repo github.com/example/sample --title Update
gh pr merge 12 --repo github.com/example/sample --squash --match-head-commit 0123456789abcdef0123456789abcdef01234567
```

The view flag is optional. The edit title must be one unquoted word of up to 100 letters, digits,
underscores or hyphens, starting with a letter or digit. Merges take one strategy from `--merge`,
`--squash` and `--rebase`, followed by the current full 40-character head SHA. Other forms stay
manual. The local operator's authenticated `gh` looks up PR and branch data with HTTPS GET
requests. It checks the exact base ref, branch protection and active rules. Requests targeting
`develop` or `main` stay manual even if GitHub reports no protection. Merges also need verified
immediate merge readiness.

`bdongle approvals explain RULE_ID` shows the common GitHub scope and supporting PRs.
`bdongle approvals explain --case CASE_ID` checks a recorded request against current GitHub
facts and explains why it needs a human when the check fails. Confirming a direct grant repeats
the lookup. The CLI head guard covers a later head change when GitHub receives the merge.
GitHub can retarget a PR without changing its head. These lookups establish eligibility at the
time of the check. GitHub approvals stay in observation mode.

The eligibility check needs a verified local Bash permission class. A trusted adapter must establish
that class from the execution scope. A command string, a description and a review answer cannot
supply that proof. Codex 0.178.0 observations lack this proof, so grant reports an unsupported or
unproven class and the service continues to observe. The CR-06 walkthrough supplies synthetic
verified scope and click events.

The fourth-request fixture varies PR numbers and worktrees. Show three prompts and a fourth eligible
request. Repeat with a different repo, a different operation, a protected target, a refusal and a
revoked rule. Each must defer. Verify an unavailable server also leaves the normal prompt intact.
`disable --all` stops new automatic decisions immediately. Use `bdongle approvals remove --host demo`
to revoke enrollment and print client cleanup steps.

## Dream and inspect

```sh
bdongle label list
bdongle label score
bdongle judge score --misses
bdongle decisions score --kind screen --set gold --misses
bdongle decisions compare --kind screen --models inkling,systemone --set gold
bdongle decisions screen enable --policy 2
bdongle decisions extract --through 2026-12-01 --dry-run
bdongle decisions extract --through 2026-12-01
bdongle dream --limit 10 --until 07:00
bdongle decisions review --queue evidence
bdongle decisions review --queue merges
bdongle decisions review --queue policy
bdongle decisions outcomes --days 30 --refresh
bdongle decisions outcomes --days 30
bdongle decisions status
bdongle decisions recap --preview
bdongle decisions screen disable
```

Set `"advice": true` in a new Decision policy draft, replay it and activate that version to enable
nightly evidence and merge advice. This setting also works with the screen off. The review queues
show disagreements. Use `decisions list --kind evidence` and `--kind merges` to include matches
and unknowns. Open a numeric case ID with `decisions show ID` for the proposed rule and evidence IDs.
Review labels record your judgment in the case history. The existing judge and merge still decide
what happens to each lesson.

Set the cutoff to a local date. Extract reads settled episodes only. A second pass over unchanged input
adds no cases. Inspect every prediction with `decisions show`. Use `--refresh` to evaluate deliveries.
The plain report reads existing results. Outcomes show opportunities, followed, missed, corrected,
overridden, no opportunity and unknown per served lesson. Compare counts on the same labeled cases. Status
shows queue sizes, service failures, skipped items and reasons, and the last completed nightly run.
The preview never posts. Production uses the existing Slack recap on change.

## Prepare training data

```sh
bdongle train build --domain code --through 2026-12-01 --dry-run
bdongle train build --domain code --through 2026-12-01
bdongle train sets
bdongle train show 7 --examples 5
bdongle train verify 7
bdongle train export 7 --format decision --out /var/lib/bdongle/private/decision-7
bdongle train export 7 --format chat --out /var/lib/bdongle/private/chat-7
bdongle train status
bdongle train doctor --host dgx
bdongle models score code-ryan --set 7
```

Build a frozen manifest with training, validation and test periods. Put related cases in one split and
exclude groups that would leak future data into training. Show row counts, hashes, invalidated examples,
exclusions and reasons. Verify refuses overlap, missing evidence, secrets and unreviewed private facts.
Export privately on local disk only. Use [Decision JSONL](https://github.com/NVIDIA-NeMo/Automodel/tree/main/examples/decision)
with state, question, type, options, label and group. Use neutral chat turns for Inkling with a verified
target response. A click alone supplies no text target. Keep automatic hypotheses separate. Never use
the evaluation labels to retrieve similar examples, train or tune on the test set.

Score uses only the verified test split. The JSON report includes case IDs, retrieval IDs, the manifest
hash, model IDs, the input policy version and metrics. Memory uses reviewed training cases from the
same host and project and requires the same client scope. The case and its review must both predate
the test decision. Approval metrics cover only ask-versus-act cases with an explicit ask and allow
choice. Accuracy counts answered, labeled choices. Coverage shows the share of labeled choices the
model answered. All results are simulated.

Use revision-pinned IDs in `decision_model` and `code_ryan_model`. Set `code_ryan_url` and
`code_ryan_model` together to compare a local candidate. Use numeric loopback with a trusted
forward or HTTPS to the local model. Keep the test split out of checkpoint selection and prompt
tuning. The endpoint confirms its configured model ID. Keep training provenance for that revision
with the trial.

Doctor runs one batch SSH probe against the configured Spark alias and reads local memory, working
disk, service health, vLLM running and waiting request counts, base metadata, tool availability and
the recovery unit. Use a host key you have verified. The Decision port must expose `/health`,
`/v1/models` and `/metrics` on the Spark loopback. Add the loopback metrics ports of any other
participating services to `workload_ports`. The probe needs Python 3 and a systemd host. Keep SSH
credentials in your SSH setup.

Set `[train_doctor]` to opt in. Provide `ssh_host`, absolute `work_dir` and `bf16_dir`,
`bf16_fingerprint`, `decision_port`, `nvfp4_model`, the executable names `training_tool` and
`converter`, and the active `recovery_unit`. Set measured trial minimums in bytes with
`min_shared_memory_bytes` and `min_free_disk_bytes`. NixOS exposes the same settings under
`services.bdongle-ingest.trainDoctor` in camel case.

The base fingerprint is SHA-256 over the raw `config.json` bytes, followed by each safetensors shard
in filename order. For each shard it includes a zero byte, the filename in UTF-8, a zero byte,
the eight-byte little-endian header length and the raw header bytes. Pin it against the approved
base. It identifies the configuration and shard layout. A full weight checksum belongs in the
checkpoint provenance.

Doctor exits 0 when the evidence meets both sets of prerequisites and 1 otherwise. Reports distinguish
a healthy running NVFP4 service from readiness for a supervised trial. Tool discovery checks
executables on PATH. Recovery discovery checks the configured systemd unit and the required commands.
The supervised trial must prove conversion and recovery before any training or deployment automation.

### Inspect Postgres

After the corresponding migrations, run `psql -X braindongle` and use these read-only queries.

```sql
select kind, count(*) from decision_cases group by kind;
select case_id, model, policy_id, route, latency_ms from decision_predictions order by id desc limit 20;
select case_id, source, answer from decision_labels order by id desc limit 20;
select id, status, vote_count from approval_rules order by id desc limit 20;
select id, domain, cutoff, manifest_hash from training_sets order by id desc limit 10;
```

## Later training and deployment

These are reserved commands for a later spec. M5 ends at datasets, scores and the read-only doctor.
Run the first trial under supervision. Keep the stock endpoint in service. Never spend money or export
to a cloud provider. Record the actual commands, tool revisions, memory peaks, elapsed time and recovery
proof before automating them.

```sh
bdongle train plan --host dgx --base decision-bf16 --fixture synthetic
bdongle train run --plan 3 --supervised
bdongle train status --run 8
bdongle train cancel 8
bdongle train recover --host dgx
bdongle train evaluate 8 --split validation
bdongle train package 8 --format nvfp4
bdongle train evaluate 8 --artifact nvfp4 --split test
bdongle train plan --host dgx --base decision-bf16 --set 7
bdongle models list
bdongle models show code-ryan/v001
bdongle models score code-ryan --set 7
bdongle models compare stock code-ryan/v001 --set 7
bdongle models promote code-ryan/v001
bdongle models rollback --to stock
```

Cancel and recover are interruption paths. Repeat the supervised sequence with an approved real set
after the synthetic trial. Start each candidate from the pinned BF16 base. Keep adapters, exported
checkpoints and hashes on the DGX, backed up on the NAS. Track run, dataset, base, settings, metrics
and active version in Postgres. Only promote an NVFP4 artifact Ryan has evaluated in its served form.
Keep a tested rollback. A schedule comes after proof of safe interruption, recovery and explicit approval.

### Verify an approval model's Tailscale peer

On the receiver, inspect `tailscale status --json` and find the intended node's
`ID` and `DNSName` in `Peer`. Set `approvalTailscalePeer` to that stable `ID`
in the NixOS module, or `approval_tailscale_peer` in TOML, and set the model URL
to the node's verified DNS name. A short name works when it matches that peer.
The receiver checks the peer ID, address and route and binds the connection to
`tailscale0`. Doctor reports a blocked route when verification fails. Other
transports continue to work without this setting. Live approval still needs project trust, click evidence, a supported client and an active policy.
The current Codex adapter does not provide the required proof, so requests stay manual.

## Private practice collection

Start with `make demo` in the development checkout. Press `a`, `p`, `a`, `s`.
Use PgDn and PgUp to read the whole Codex wrapper. Press `u` to undo the
skip, then `s`, `a`, `x`. Expect one unwanted allow among one Ask and one
extra prompt among two Allow answers. The skipped action and the wrapper
get no verdict. Press Esc and `q` to quit. The demo uses fake data in memory.
Try individual screens with `make demo-review`, `make demo-coverage`,
`make demo-compare` or `make demo-feed`.

Run `make demo-long` for a 289-character command, a long path and a
multiline wrapper. On the first request, compare the instruction to keep
the draft local with the final `demo-send` step. Move to the fourth case
and press End to read the last paragraph. Nothing runs.

### Collect or catch up

**Before upgrading**, set `services.bdongle-ingest.practiceCollect = false;`
to opt out of automatic refresh. By default an enabled NixOS collector runs
`bdongle-practice-collect.service` after scheduled ingest and episode build
succeed. It stores copies of commands, snippets, context and outcomes from
all hosts in private local PostgreSQL. Allow extra space for this history.
The job logs counts or a fixed error. It needs no network, hooks or model.
A failure leaves ingest and its alerts alone. Switching it off keeps past cases.

After migration 0037, check space and try the following on the collector.
Keep reports and database output private.

```sh
bdongle lab coverage --days 7
bdongle lab collect --dry-run --summary
bdongle lab collect --summary
bdongle lab collect --summary
```

Overlapping runs wait for each other. The second run should show `new: 0`
unless new data arrived. Rerun after a missed job or late arrival. Omit
`--summary` for source counts and case IDs. Inspect a conflict with
`bdongle lab show ID`. The prior evidence stays intact. A changed input under
the same native call ID needs investigation.

Claude Code Bash, pi bash and Codex exec_command and shell_command supply
direct actions. Codex exec and functions.exec can supply a **wrapper**.
The collector looks for calls to `tools.exec_command(` or `tools.shell_command(`
outside comments and quotes, with optional spacing. It skips template strings,
including expressions inside them. Aliases and computed names can escape
detection. Regular expressions can fool it. It never evaluates the code.
One answer covers the whole snippet, even if it mentions several calls.
Neither the snippet nor a successful result proves execution or approval.

### Switch private views

The interactive `lab tag`, `coverage`, `compare` and `watch` commands open their
own view. Press `1`–`4` to switch, or `v` to open the menu and use arrows and
Enter. Esc closes the current dialog, then returns to Tag. Notes keep typed keys
as text. Switching only reads saved data; it does not collect, predict or run a
comparison. A missing view shows the command needed to create its data. Help uses
left and right for topics and up and down to scroll; `r`, `x` and `c` explain
those actions without running them. `q` quits.

### Tag saved requests

Run `bdongle lab tag --limit 5` in a terminal to review up to five
untagged requests. The default sample groups exact repeats when their scope is
known, may pair two recorded commands that differ by one flag, and draws one
remaining case at random. The five include direct calls and wrappers
and span hosts when available. Within groups, reported denials come first.
The screen lists eligible groups and the selected count. This deliberate bias means the sample is not an accuracy estimate.
Each answer applies only to its own case.

Use `--sample recent` for the previous newest-first order, `--limit N` for a
different batch size and `bdongle lab tag --resume` to return to the saved
batch and position.

The Tag queue shows up to five rows on a large screen. The demo previews
each command. Private practice shows the selected command and keeps the
other commands hidden. Press `f` to hide or show the list. Small windows
give the space to the selected request. Resize to at least 48 columns
and 22 rows. Green marks the selection, orange marks flags and yellow
marks effects and scroll hints. Terminals with fewer than 256 colors use
monochrome. Set `NO_COLOR` to turn colors off.

Use ↑↓ to browse requests and ←→ to choose a tag. A line number marks each
source line. ↳ continues the same line. PgUp and PgDn scroll, `[` and `]`
move one row, and Home and End jump to the start and end of the request.

Use Enter on the focused choice, or press `a` to delegate next time, `p` to
ask first, or `s` to skip. `c` opens context, `e` keeps an optional note,
and `r` shows the reviewer report, stored prediction and current tag.
`x` shows disagreements with stored predictions. Use `b` and `n` to move,
`u` to undo a saved tag, `?` for Help and `q` to quit. `bdongle lab show ID`
includes the full tag history.

`bdongle decisions review` opens operational approval cases in the same
terminal layout. Changing an operational Allow to Ask can suspend a matching
live rule. Redirected input uses the line commands. The private lab saves
practice tags in its own tables.

### Score the saved Tag batch

Before starting the next batch, run `bdongle lab score` or
`bdongle lab score --json`. Each run sends fresh requests to the configured
Decision model on the Spark. It uses the prompt version from the start of
the batch and checks the same connection rules as `lab predict`. Only a
current, explicit Tag answer on an unchanged, verified direct archive call
qualifies. The model sees the host, command and known request fields.
It gets no notes, answers, output or prior examples. A session folder
does not establish the working directory of a command.

Read unwanted allows first. Each means you chose Ask and the model chose
Allow. An extra prompt means you chose Allow and the model chose Ask.
A probability below 0.5 means Ask, 0.8 or above means Allow, and the rest
abstain. Only pairs of verdicts enter the totals. Errors, unfinished cases,
skips and other gaps stay visible. Five calls cannot establish safety for
rare losses. Test synthetic targets with different evidence before any live use.

Reopen the private record with `bdongle lab score --show ID` and optionally
`--json`. This reads the original run offline. A stale flag means the input
or answer changed or disappeared. A new score uses corrections. A new Tag
batch replaces the current review but leaves past scores intact. On interruption
the run keeps finished answers. Find recent runs without reading command text.

```sql
select id, created_at, jsonb_array_length(snapshot->'cases') as cases
from practice_score_runs order by id desc limit 10;
select run_id, result, count(*) from practice_score_results group by run_id, result;
select origin, count(*) from practice_cases group by origin;
```

### Check collection coverage

Run `bdongle lab coverage` on brain-dongle from any working directory. It
opens Check sources in a terminal. Use the arrows to select a row, Enter
for details and ? for help. Redirect output for a plain report or use
`bdongle lab coverage --days 14 --json` for aggregate data. The default
window is seven rolling days.

- Check the host's last pull and attempt first. An unreachable host may be
  asleep. A successful pull reports what the collector saw. It cannot
  prove that every source exists, that new files arrived or that ingest ran.
- For Claude Code, check `~/.claude/projects/`. For Codex, check
  `~/.codex/sessions/`. For Pi, check `~/.pi/agent/sessions/`. Confirm
  the agent ran on that host and writes there. For atuin, check
  `~/.atuin/data/history.db`. Its command count measures shell activity.
- If a source was present on the last pull, check the latest ingest run and
  the source's file and parse counts. Activity uses the timestamps inside the
  records. Undated entries and inconsistent file links have separate counts.
- Check host enrollment and the Codex evidence hook when a feed is absent.
  A known decision is a report with a unique archived Codex call. The
  receipt totals include unmatched reports and count each event once
  after enrollment. A report marked `user` names its reported source.
  Execution, approval requests and model predictions have separate counts.

Each agent row splits dated, linked calls into direct actions, shell wrappers,
other wrappers, questions, unresolved inputs and other calls. A group of
picker questions counts once. An acknowledgment gives no answer. Among
eligible calls, `saved` counts cases whose evidence still matches and
`needs_tags` counts saved cases without a current answer. A current Allow
or Ask makes one whole wrapper a private `wrapper_candidates` entry.
Undo restores the prior answer or removes it. Skip creates no label.
Practice never grants permission, exports examples or trains a model.
Wrappers stay out of prediction, Feed requests, scoring and prompt comparison.

Coverage reads stored data. It works without a Git checkout and does not
contact hosts or models.

### Private prompt practice

`bdongle lab prompt` shows the stock instruction and saved practice versions.
Run `bdongle lab prompt --edit` to edit the latest version in `$VISUAL` or
`$EDITOR`. Review the diff and confirm to save. The private version does not
change the active policy. To try an earlier version, use its ID:

```sh
bdongle lab predict CASE_ID --prompt VERSION_ID
bdongle lab show CASE_ID
```

A failed prediction can be retried with `--retry`. The tag screen uses saved
predictions for the prompt pinned when the batch starts; it does not call the
model. In Reveal, P(Allow) is the probability of allowing the request. For an
Ask result, confidence is its complement. Mistakes counts only matching saved
predictions. Missing, stale, abstaining and failed results are not answers.

For aggregate inspection, use `select count(*) from practice_prompts;` and
`select count(*) from practice_predictions;`. These tables are separate from
live policies and grants.

Compare two saved versions on the latest current tags, or reopen a saved run:

```sh
bdongle lab compare OLD_VERSION NEW_VERSION --limit 20
bdongle lab compare --show RUN_ID
```

The run freezes its tags and evidence before calling the model. Reopening it
makes no model calls. A stale mark means the current tag or evidence changed;
the saved counts still use the original snapshot. The table starts with changed
answers. Press `d` for all cases, use arrows to select a row, Enter for details,
`?` for help, Escape to go back and `q` to quit. Redirected output gives a text
report. Both error counts use cases where both versions answered. Errors, skipped inputs and abstentions appear separately. A `!` marks a new
unwanted allow, and `*` marks a stale case. This selected practice sample may include cases
used to edit the prompt and cannot measure general accuracy.

### Follow practice requests

Run `bdongle lab watch` in a separate terminal, or add `--prompt VERSION` to
select a saved prompt. The feed reads the 20 most recent cases every five
seconds. Transcripts appear after ingest and `bdongle lab collect`.
Press `c` to collect on demand.

Use arrows to select, Enter to review the focused case, `g` to predict a direct call,
`a` or `p` to tag Allow or Ask, `s` to skip, `e` to add a reason, and `u` to
undo. Press `n` for new arrivals, `?` for help and `q` to quit. Predictions
and tags are private practice and do not change live permissions. Prediction
and collection can take time; the feed remains usable while they run.
