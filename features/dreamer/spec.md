# Watch Dreamer from the terminal

Ryan opens `bdongle dreamer` to see what the nightly job is doing. If the
numbers stop changing, he can tell a wait for the Spark from a missing
update. He can inspect a lesson and see how much work remains in the morning.
The viewer never starts a dream. Keep [`bdongle dream`](../../src/brain_dongle/commands/dream.py),
status, recap, scheduling, approvals and lesson rules unchanged.

## Try it first

Add Dreamer to `make demo` alongside the existing review screens. Keep their
shortcuts. `make demo-dreamer` opens Watch directly. Use the same renderer
with synthetic data. Skip config, database access, network calls and writes.
Mark each demo screen. With redirected output print one plain Watch frame starting
at 156 / 240 processed, 148 reflected and 8 screen skips.

1. On **Watch**, let the batch advance. Space freezes the display only.
   Use left and right or p and n to cycle through running, waiting for the
   Spark, stale, failed and finished examples. Use r to restart the example.
2. Press **2** for **Activity**. Pick the held lesson about fixture names.
   Enter shows why the judge rejected an example about a file name.
3. Press **3** for **Morning**. Compare a failure after 42 episodes with a
   successful night with zero work. Neither changes the current queue.

Try this at 80×24 and 70×22 before wiring in real data. Use bordered tables,
aligned counts, a clear selection without color, visible keys and example
help. Honor NO_COLOR. Resize safely and give a size hint in smaller windows.

## Read the collector

`bdongle dreamer [watch|activity|morning]` opens Watch by default. Switch
with 1–3 or Tab. Use arrows or j/k to pick rows, Enter for details, Esc to
go back, ? for help and q to quit. Keep the selected record stable by ID
on refresh. If it disappears, say so. Let long details scroll. Restore the
terminal on errors and interrupt. Keep the demo state controls out of the
real viewer. Space pauses or resumes refresh, with a visible pause label.

Use `--plain` or redirect output for one bounded text snapshot of the chosen
view with no terminal codes, key prompts or polling. Use local times with
dates. Read a consistent snapshot per refresh, roughly every five seconds
on Watch. Keep expensive history and queue queries off that path. Leave no
open transaction while waiting for keys. On a lost connection mark the last
view out of date and retry. If a migration is missing, suggest `bdongle db migrate`.
A failed plain read exits nonzero with a short safe error. Never migrate,
take the worker lock, mark a recap sent or contact the Spark from the viewer.

### 1 · Watch

Show the latest run ID, model, prompt version, start, cutoff if set, last
report time, stage and recent activity. With no history say “No runs yet”.
Distinguish catch-up, saved notes, judging, reflection and optional Decision
work as they occur. Show notes filed, corrections, lesson changes and failed
attempts so far. Show a small list of recent steps with times and counts.
Use fixed descriptions. No raw errors or transcript text here.

[Dream](../../src/brain_dongle/dream.py) currently saves its totals on exit.
Add a forward SQL migration with nullable progress fields on dream_runs,
including reported_at. Keep one bounded snapshot per run. Store only times,
stage, wait state, counts and fixed reason codes. Keep progress separate
from final counters so alerts keep their current meaning. Publish on stage and wait
changes, during work and on each 30-second wait check. Make updates visible
to another connection before sleeping. Bound writes and avoid blocking the
worker. A reporting failure must leave normal work, locking and final saves
intact. Preserve the existing handling of interrupted runs.

- Show “Waiting for the Spark” only when the worker reports contention.
  When metrics fail, keep reflecting as today. Show “Metrics unavailable”
  when Decision work must wait for a reading. After 90 seconds without a
  report show “No recent update” and label the counts as last known.
  A fresh report clears the warning. For a running row without progress
  show “Progress unavailable”. Never infer failure from age or show the
  initial zero defaults as measured totals.
- Freeze the batch size when the worker takes the ready list, capped by
  its episode limit. Before then show no denominator. Count each episode
  once. A missing context leaves a slot unresolved unless the existing
  worker fills it from the list. Processed equals saved reflections plus
  screen skips. Show both counts, plus the number in flight, queued
  and unresolved. An attempt that
  fails after a saved reflection adds no extra episode. Keep new arrivals,
  catch-up merges, notes and Decision work outside this batch. Show an
  empty batch without a percentage. For two planned episodes with one
  saved and one waiting, plain output includes “1 / 2 processed”.
- Final status and completed saves win over any progress report. Distinguish
  OK, stopped and failed. Show time or limit as the stop reason only when
  recorded. Keep unknown reasons unknown, including on older runs. A full
  episode batch alone does not mean the job finished. When the next run
  marks a previous run interrupted, label its counts as last known
  or show unknown. Never treat untouched zero defaults as final counts.

### 2 · Activity

Show up to five lesson changes since the latest run started, newest first.
Label the time range. A manual change can happen in the same
interval. Do not attribute changes to the worker by time alone. Show action,
lesson ID, current rule, scope and status. Include new, reinforced, narrowed,
replaced and promoted lessons. Identify manual changes separately where
known. Show a held result only with proof of a hold. Today the judge can
return held without writing a lesson event. Record a small explicit hold
event tied to the lesson when needed. Extend the lesson_events constraint
in a new migration and exclude holds before recap groups events by action.
Test both held-only and mixed nights. Keep the judge result intact if
reporting fails. Never infer a hold from candidate status.

Enter shows the linked evidence, including the episode ID, agent, host,
folder and branch where known. Show the relevant exchange and reason only
when the records support them. Separate a human reply from a model verdict.
Show qualifying episodes, sessions and days. Keep rejected evidence visible
with its reason and exclude it from support. Reuse lessons.sightings_many.
Check the event, lesson, evidence, episode, session and project links
before showing source details. On missing or conflicting links or scope,
hide excerpts, verdict text, host and paths and mark the source unavailable.
Separate lesson-wide evidence from the cause of a specific event. A promotion
can lack an episode ID. Never substitute another session or repo.
Keep evidence text out of plain output. Select the newest change by
default. Include the selected lesson's
supporting and rejected counts there, e.g. “1 supporting” and “1 rejected”.

This is a local owner view. Preserve repo and client boundaries. Treat all
stored fields as untrusted, including names, paths and model replies. Bound
text and neutralize terminal escapes and misleading control characters in
both modes. Never execute collected text, copy excerpts into progress,
send data, or log private content.

### 3 · Morning

List the seven most recent finished runs by start time and ID, newest first.
Show start, finish, result and processed total, including screen skips.
Select the latest finished run by default. Plain output includes that
run's total, e.g. “2 processed”. Omit the running job from this view.
Enter shows model, prompt, corrections, new, reinforced, narrowed, replaced
and failed attempts. Show a safe failure category when known. Keep partial
counts. For legacy rows with missing counts say unknown where the defaults
cannot distinguish interruption from zero work. A successful empty run
really has zero work.

Show today's queue separately, e.g. “1 ready”. Use the configured model,
current prompt and [existing readiness and seven-day repeat rules](../../src/brain_dongle/dream.py).
Show repeats over corrections, with no percentage for zero corrections.
Missing model config leaves these metrics unavailable and history readable.
Changing the selection never changes these current measures. Show a next
window only if the schedule is known.

## Checks and limits

Run the acceptance examples with disposable PostgreSQL and fake services.
Add tests for concurrent reads, limits, skips, late arrivals, failed merges,
worker interruption, report-write failures, lost connections, legacy rows,
scope mismatches, hostile text and terminal navigation. Check old recap and
status behavior. Verify that viewing makes no writes or outbound calls.
Review the viewer and data boundaries independently. No job controls,
lesson edits, new service, alerts or changes to what agents receive.

Inspect a disposable database with these read-only queries.

```sql
select id, status, started_at, reported_at, finished_at, reflected
from dream_runs order by started_at desc, id desc limit 7;

select lesson_id, action, at, episode_id
from lesson_events order by at desc, id desc limit 5;
```

After release, optionally compare a real wait and the next morning's totals
with local status and the worker's summary. Keep that check private.
