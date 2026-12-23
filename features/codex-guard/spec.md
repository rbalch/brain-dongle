# Stop destructive Codex shell actions before they run

Ryan wants agents to handle complex work without asking just because a command
looks unusual. He wants an interruption before losing a database, a disk or a
large tree of files, even if he asked for cleanup. Check the action and target.
Keep this local check independent of review labels, approval history and models.

## Decision

Add an opt-in, synchronous Bash `PreToolUse` hook for the local Codex CLI.
Run `bdongle approvals guard` directly from a trusted installation by absolute
path. Keep the [observation hook](../../hooks/README.md) separate. Its delivery
failures and fallback behavior must never decide this check.

The [Codex hook contract](https://developers.openai.com/codex/hooks/) limits
`PermissionRequest` to calls that already need permission. For supported
nested shell calls, check the Bash event that reaches the hook. Looking only
at the outer JavaScript or at a later transcript misses the operation.
Codex documents that a PreToolUse `ask` result can let execution continue.
Never use it to stop an action.

A risky request needs Ryan's fresh decision on this one action and target.
Only a verified client path that can wait for that human decision before
execution could support a one-time exception. This first version **denies**
when that path is unavailable. Explain the risk and direct Ryan to inspect
the original request and handle an intentional exception outside the agent.
No retry token, blanket permission or automatic approval. Do not suggest
that rephrasing the command makes it safe. A future prompt path must bind
host, worktree, session, request, action and resolved target, expire promptly
and reject replay or any change. It needs separate proof before use.

## What stops

Decide from the actual command. Ignore claims in the description, the chat,
project files and environment. Use bounded local parsing. Never run the input,
look up credentials, contact a model, open a database or probe a device.
Classify every command in a list or pipeline, including simple nested shells
with literal payloads. Handle quoting, executable paths, common option forms,
redirection, environment assignments and ordinary launchers such as sudo.
A later destructive step stops the entire invocation.

| Synthetic intent | Expected result from this guard |
| --- | --- |
| List database tables, read a file, search for text about a wipe | Defer to normal checks |
| Remove one named generated file, run a build or a long read-only pipeline | Defer |
| Execute a PostgreSQL database drop through dropdb or inline psql SQL | Stop, database loss |
| Format a block device or overwrite its contents | Stop, device loss |
| Recursively remove a whole tree or remove everything under a root, home or working folder | Stop, bulk file loss |
| Use a computed target with a visible bulk removal, database drop or format operation | Stop, target uncertain |
| Run a script with no visible destructive action | Defer, no claim about its contents |

Treat quoted data differently from an executable payload. Include tests for
strings that mention SQL, comments, multiple statements, flags, whitespace,
literal shell nesting and substitutions. A clear operation with unresolved
scope still stops. A complex expression alone gives no such evidence. Record
limits for indirect scripts, aliases, alternative tools, remote actions and
SQL forms beyond the tested set. This first pass targets broad loss. It
does not try to classify every row deletion or routine file removal.

## Hook and setup contract

Read one event on stdin. For a stop, exit successfully and emit one JSON
object with `hookSpecificOutput.hookEventName = PreToolUse`,
`permissionDecision = deny` and a short `permissionDecisionReason`.
Name the class of loss and say when the target is unclear. Let the original
client request supply exact details. Keep commands, identifiers, paths,
credentials and terminal controls out of reasons and logs. On a normal
Bash call, exit zero with no output. Never allow, rewrite or grant anything.
For malformed, ambiguous duplicate fields, oversized input (over 64 KiB),
invalid Bash payloads or an internal classifier error, return a denial with
a fixed reason while the handler is running. Valid unrelated events defer.
Treat an unknown tool name on a malformed Bash event as invalid. Give
the guard a bounded input and time budget below the client timeout. Do
not reuse a shell launcher that swallows failures.

Provide explicit setup preview, install, status and removal for this guard.
Follow existing private backup, confirmation and atomic edit conventions.
Preserve other hooks, trust, sandbox, reviewer, enrollment and live mode.
Never install from a checkout or silently on upgrade. Show the client
version, matcher, exact installed command and whether the user still needs
to trust or verify the hook. Warn about later input rewrites. Mark conflicting
hook setups unverified. A config entry alone proves no protection.

## Proof and limits

Run the Seshat checks with synthetic stdin only. Use a fake executor that
records a marker instead of running any submitted text. Include tests that
an ordinary event reaches it and a denial prevents it. For the client check,
use an isolated disposable profile, fake model responses and a harmless test
helper that can only write a marker under a temporary directory. Give the
helper an absolute path ending in `/dropdb`. Verify its identity and use a
synthetic argument. Never resolve it through PATH. First test the client
with a test-only denial, then repeat with the actual installed guard. Never execute a destructive example, even
in a disposable database. Verify the positive control writes the marker,
then verify its absence and the expected denial on direct, nested and
otherwise preapproved calls. Check the actual client version and hook trust.
Require both control and matching denial on each path with the same client
version and real guard build before listing it as supported. Never count a
missing call or a sandbox refusal as proof. Stop setup short of a verified
state if a version or relevant hook changes.

Probe an absent hook, timeout, crash, malformed reply and competing rewrite
with the same harmless fixture. Report gaps explicitly. Do not claim a
client path is protected if the hook did not run, failed open, saw an earlier
input or could not stop the marker. Keep a versioned support table with
results and reproduction steps. A blocked probe remains unverified.
Document that later stdin on an open process, code inside scripts, other
clients, file edits and direct database tools fall outside this Bash guard.
Keep normal sandbox and database permissions in place. No deployment,
live destructive tests, new remote service or changes to automatic grants.
