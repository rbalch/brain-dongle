# Decision context

Run `make demo` and follow the [five-call walkthrough](../../docs/code-ryan-cli.md#private-practice-collection).
Tag one whole Codex wrapper or a direct action at a time. Use `bdongle lab score`
before starting the next batch. The report shows unwanted allows first.
The synthetic example has three verdicts, one skipped call and one local
wrapper. Five calls cannot show how safe a model is against rare losses.

## Choices made

- From the session’s last five direct actions with known paths, show only
  earlier turns in the same folder. Never carry wrapper code into another case. The scanner skips
  comments and quoted text, including templates. It cannot resolve aliases
  or reliably distinguish regular expressions.
- Migration 0037 keeps the ordered private snapshot and appends each verdict
  separately. A missing verdict after interruption stays unfinished. Only a
  new run contacts the model. Reopening keeps the original answers and counts.
  Undo checks who supplied the restored answer. Feed answers stay out of scoring.
- Check agent, client ID, project and file links before using evidence.
  Keep client IDs private. After three scope findings, extend the checks
  and run both acceptance and rejection examples in the project suite
  and in Seshat. The [control](../../ledger/controls/verify-archive-scope.json)
  links the findings.
- Serialize collection in PostgreSQL and stream 128 rows at a time.
  Replace repeated scans of earlier hook records with a grouped query.
  NixOS starts a separate local job after successful ingest and episode
  build. Set `services.bdongle-ingest.practiceCollect = false;` before
  upgrading to opt out of extra private storage.

## Evidence

The Seshat comparison improved from 1 of 13 to 13 of 13 with no regressions.
Independent reviewers checked the code, tests and data boundaries. Tests use
disposable PostgreSQL and loopback fakes. The NixOS module check covers
defaults, opt-out and alert wiring.

Run `nix develop -c uv run pytest -q -s tests/test_dc_refresh.py -k 'large_refresh or hook_client'`
to repeat the synthetic measurement. With 5,003 calls and 500 unmatched
observations, collection added 5,503 cases in 0.72 s. A repeat added zero
in 0.53 s. A three-day-late call added one in 0.54 s. The pytest process
peaked at 55,480 KiB RSS. Earlier case and outcome row versions stayed
unchanged. This measurement excludes PostgreSQL memory.

## Private checks after release

Check storage and time the backfill privately. Verify the scheduled job,
review five cases and try a score on the Spark. Before considering live
use, test rare losses separately with synthetic targets and missing facts.
This feature changes no live grants or training sets.

## PR 229 follow-up · Tag queue

Ryan chose the queue layout and asked to test long commands and tasks.
The demo and private Tag share the Python renderer. Only the demo previews
other commands. Small screens hide the list. The command wraps without
losing indentation. Numbers mark original lines and arrows mark continuations.
The terminal uses direct color, indexed colors or monochrome.

Try `make demo-long`. Check the final send step, then move down three times
and use End to read the last instruction. Resize to 48 by 22, open Help
and close it. The same request and scroll position should remain in view.

All 12 new queue tests passed. Independent code and privacy reviews caught
a clipped time, misplaced flag colors after combining accents and a scroll
reset after Help. Regression tests cover all three fixes. The original
comparison still passes all 13 checks. The full suite passed 2,015 tests
with two expected skips. Five approval setup tests failed on the first
run and passed in isolation and on rerun without approval setup changes.

## PR 229 follow-up · Quieter colors

After trying the queue, Ryan asked to replace the blue panels with subtle
green, orange and yellow accents. The 256-color version now uses gray
backgrounds throughout. The direct-color version uses charcoal panels and
a muted green selection. Both use orange for flags and yellow for effects.

The new background check caught the old navy panels. All 12 queue tests
passed, and an independent reviewer checked the palette. Terminal checks
of `make demo-long` covered direct color, 256 colors, eight colors and
`NO_COLOR`. The original 13 scenarios still pass.

The default parallel runs had intermittent approval setup failures.
Setting the test distribution through the environment also affected
nested PostgreSQL checks that need two workers. Grouping only the outer
run by file passed 2,015 tests with two expected skips. Repeat with
`nix develop -c make check 'TEST_WORKERS=8 --dist=loadfile'`.
