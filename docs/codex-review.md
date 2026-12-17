# Codex review

Apply this policy only in Codex. It replaces the shared score target, cheap
nit fixes, duplicate checks and repeat review steps. Keep the shared acceptance
tests, live rules, safety checks, approval holds, triage and draft PR process.

## Approval

For a ready `local-build` task PR, require APPROVE and 5/5 from both reviewers
before opening or merging. Each scores their own scope. Together they must
prove all five claims. Optional polish carries no penalty and starts no fix round.

| Claim | Evidence |
| --- | --- |
| Works | Both builder and code reviewer ran Try it from clean state and matched the expected output. |
| Correct | Tests cover the agreed behavior and likely failures. The reviewer verified the red proof and the same tests pass at HEAD. |
| Secure | Name the risks checked and the results. Check relevant paths for untrusted data, raw file writes, secrets, scope leaks and outbound calls. |
| Maintainable | The change fits the design. A blocking design finding names a current problem, its cost and a bounded fix. |
| Verified | Required checks passed on the reviewed code. Cite results and say what they cover. |

For `pr-feedback`, keep the risk policy and exceptions in `AGENTS.md`, including
the 4/5 floor. An accepted limitation can still earn 5/5. Keep the stage and
prior decisions through fixes and re-reviews. Missing evidence needs a focused
check. Report unresolved checks as `not_run`, with what would settle them.

## Who runs each check

For Codex, this exception replaces the shared reviewer’s automatic block on
edits after the red commit. A mechanical test correction may proceed under
[the build guidance](codex.md#keep-an-approved-build-moving). The reviewer
must verify the original proof, inspect the tests-only correction, reproduce
the corrected failure on the pre-change code and confirm the same corrected
tests pass at HEAD. Record both proofs. Block any change that weakens the
criterion or lacks proof. A change to the agreed behavior needs Ryan’s decision.

- The builder commits the acceptance tests alone and runs them and Try it red
  before implementation. Then run Try it green and `make check` on the clean
  final commit. Save actual logs for the reviewer.
- The code reviewer independently runs the acceptance tests at the red commit,
  verifies why they fail, returns to the task branch and checks that the tests
  stayed unchanged. Run Try it independently from clean state. Use synthetic
  fixtures, the test database and fake services. Keep live checks separate.
  Never publish collected data, real rows or secrets.
- Inspect the full gate log before reusing it for the gate, its components and
  green tests. Verify that the run included the acceptance tests. Run any
  missing checks. Both reviewers still run focused probes in their own checkouts.
  Use separate scratch files, test schemas and ports. Undo any test changes.
- For a doc, skill or preference check-in, use the single reviewer pass from
  orchestrate 4.4. Mark red proof, green at HEAD and Try it `not_applicable`
  with the reason. Trace affected workflows and test the settings or instructions
  directly. Keep `make check`.

Record the checkout, commit, Git tree ID, clean status before and after, command,
scope, relevant environment and fixtures, exit code, summary and log path. Check
for untracked inputs. Keep evidence available through review. Rerun a missing,
suspect or stale check. After any tracked change or a failed gate followed by a
fix, run the full gate again. A squash can carry results forward only if
`git rev-parse <tested-sha>^{tree}` and `git rev-parse HEAD^{tree}` match and
inputs and environment still match. Record both SHAs. Recheck any scope that
depends on a changed base. Keep the epic and CI checks.

## Fix rounds and reports

Read both task reports before sending one numbered fix list. Give each finding
a trigger, evidence, consequence and condition for closing it. Keep decisions
by failure condition with the original report or thread. Reopen only for new
evidence or Ryan’s override. Review fixes and possible regressions. Retain valid
red proof and rerun affected Try it steps. Keep earlier results for unchanged
steps. Triage all findings, including those fixed.

After two failed rounds on one dispute, send a fresh reviewer the task, current
code, both positions, evidence and closing condition. This replaces automatic
deference to the reviewer. If that review cannot settle the case, ask Ryan.
Never treat a round limit as approval. Keep `NEEDS_HUMAN` stops.

The code reviewer owns `review.md` and `review.json`. Keep the shared fields
and result values. For each required check add `source` (`executed`, `reused`
or `none`), `tested_sha`, `tree_id` and `evidence`. Use null for missing values
and explain gaps and reuse in `notes`. Both reviewers report `claims` keyed by
`works`, `correct`, `secure`, `maintainable` and `verified`. Each has a `status`
(`proved`, `unproved` or `outside_remit`) and an `evidence` list. For scores below
5, give the gap and next action in `score_reason`, otherwise use null.
The orchestrator checks coverage and includes synthetic Try it results,
verification, limits and Choices made in the PR.
