# Dreamer

Run `make demo-dreamer` or press **5** in `make demo`.
[The walkthrough](../../README.md#watch-a-dream) covers Watch, Activity and Morning.

## Choices made

- Migration 0038 keeps one report per run. The worker reports stage and wait
  changes and each wait check. During ordinary work it writes at most once
  every five seconds. A slow call can delay the next report.
  Short database timeouts let it skip a report under contention. The worker
  saves final counters first. A missing final report can leave the skip
  breakdown or stop reason unknown.
- Each refresh opens a read-only snapshot and closes the connection before
  waiting for keys. Only Morning queries the current queue. A model name
  suffices. The viewer needs no model URL or schedule and shows no next window.
- Migration 0039 records holds separately. Recap ignores them. Activity
  prioritizes the event and rejected examples among up to 50 examples per
  change. If the viewer cannot verify source links or scope, including
  language-only scope, it hides the exchange and source details.
- Review caught a case where two transcripts shared a host and tool.
  The [archive scope check](../../ledger/controls/verify-archive-scope.json)
  now verifies transcript paths as well as client claims. A newer version of
  the same transcript still qualifies. The checks cover the human request,
  agent answer and next human reply separately.

## Verification

The Seshat comparison improved from 1 of 13 to 13 of 13. No checks regressed
or remained blocked. Both archive scope proof cases passed. Independent
reviewers checked the implementation, tests and data boundaries.

`nix develop -c make check` passed 2,083 tests and skipped two nested probes.
The tests used disposable PostgreSQL and fake services. The two inspection
queries in the spec showed a stopped run with one processed episode and
a new lesson event. At 80×24 and 70×22 the CLI showed progress, paused,
opened Activity details, switched to Morning, showed help and restored the
terminal on exit.

## Private check after release

After migrating the collector, optionally compare a real wait and the next
morning's totals with the worker summary and `bdongle status`. Keep the
results private. No live database or model took part in these checks.

## PR #231 follow-up · Terminal startup

[CI run 52335264185](https://github.com/rbalch/brain-dongle/actions/runs/52335264185/job/161864339052) failed 17 tests on an empty first screen. The shared test reader stopped after a 50 ms gap even if it had only received terminal setup codes. Delaying the first draw by 250 ms reproduced the failure.

**Choices made**

Wait for visible text on the first read. Keep the four-second deadline, child exit handling and later key checks. No application or workflow changes.

Likelihood 4/5 and impact 3/5. One startup delay can fail several test files and block review. Independent review approved the fix. All 80 focused tests passed, including the new regression test and the 17 original failures.

Four unrelated approval setup tests failed intermittently in the default local run and passed on rerun. Grouping tests by file with `nix develop -c make check 'TEST_WORKERS=8 --dist=loadfile'` passed 2,084 tests with two nested probes skipped. All 13 original Dreamer scenarios still pass.
