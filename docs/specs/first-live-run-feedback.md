# First live run feedback

## Goal

From a personal Git checkout on brain-dongle, run `bdongle approvals setup`.
Get a scored Codex permission request or a precise reason why the next step
cannot run. Keep control over which connection the model can use. A first
live **test** still leaves command approval with the human.

## What the first run exposed

Enrollment worked, but setup printed a mix of install, telemetry and removal
instructions. The operator had to edit JSON and TOML and discover a project
reviewer override. A disabled receiver returned 404. The running service also
kept old settings after a deployment. Once delivery worked, model health
passed while every approval prediction failed before the model call.
The health check and the scorer disagreed about the same URL.

## Approach

### One transport decision for approval scoring

Apply [ADR-0005](../adr/0005-approval-transport.md) to the receiver's
outbound System One calls. This replaces the tunnel-only wording in
[M5](m5-code-ryan.md) for approval scoring. The host hook still needs its
own credential and loopback or HTTPS. Keep the existing health probe useful
for general model checks. Report approval compatibility separately.

| Model connection | Observe | Eligible for live checks |
| --- | --- | --- |
| Verified Tailscale peer and path | Yes | Yes |
| HTTPS with certificate and hostname checks | Yes | Yes |
| Numeric loopback HTTP | Yes | Only with the existing tunnel attestation |
| Plain LAN HTTP | Warn before sending | Only with explicit insecure opt-in |
| Other plain HTTP | Block by default | Only with explicit insecure opt-in |
| Invalid URL, failed TLS or failed peer verification | Block | Block |

The explicit opt-in also permits observation at the configured plain HTTP
origin. It never turns a failed secure check into a retry over plain HTTP.
Use `allowInsecureApprovalTransport` in NixOS and
`allow_insecure_approval_transport` in TOML, default false. For plain LAN,
limit automatic classification to RFC 1918 or IPv6 ULA unicast destinations
outside Tailscale ranges. Pin the classified destination for the request.
Warn in setup, doctor, decisions status, live confirmation and the receiver
log. State that commands may include secrets and a forged answer could
influence an automatic approval. Keep warnings out of hook stdout.

Prefer Tailscale when the owner selects a peer. Verify the intended node
and actual route, including for a short DNS name. Never infer trust from a
suffix or IP range. Keep the prior manual fallback, project trust, click
proof, rule, policy, deadline and final recheck. Current Codex lacks that
proof. A secure route alone cannot unlock live execution.

### One resumable local setup

1. Discover the host, checkout, client and service. Run all independent
   checks before edits. Distinguish a reachable model from a working
   receiver and an allowed path. Show next actions for missing settings.
2. Show the proposed edits and privacy impact. After confirmation reuse
   or create enrollment, merge both hooks and offer manual review. Preserve
   unrelated config and backups. Detect project overrides. Give the user
   the exact remaining Codex trust action and a harmless test prompt.
3. Match a fresh authenticated observation to this probe. Report delivery,
   prediction, reviewer and project trust separately. Confirm the Git scope
   before enabling observation. Reruns skip completed work. A stored case
   with a prediction error cannot pass. An abstention with valid probabilities
   can. Keep telemetry and teardown out of the normal instructions.

## Decisions

- Ryan chose verified Tailscale over mandatory Serve or SSH and wants an
  explicit HTTP exception even for live approvals. See ADR-0005 and
  P-1217-let-the-owner-choose-approval-transport (pending).
- Setup should perform the work and check it. P-1217-setup-should-finish-the-job
  (pending). This plan absorbs the local CR-18 draft.
- Keep complete private observations per P-1216-keep-local-approval-observations-intact.
  Use hand-written synthetic cases for all tests and public examples.

## Follow-up: FL-07 and FL-08

FL-07 clarifies setup output. FL-08 installs user-wide hooks from any directory,
checks the next normal request through read-only status, and keeps the guided
project test under `--verify`. Project trust remains a separate confirmation.

## Tasks

| ID | Depends on | What Ryan can try |
| --- | --- | --- |
| FL-01 | — | Diagnose a blocked model route and see a warned LAN prediction. |
| FL-02 | 01 | Verify a Tailscale peer and reject a changed route. |
| FL-03 | 02 | Compare live transport eligibility with and without the HTTP override. |
| FL-04 | 03 | Preview setup and diagnose missing settings or a stale service. |
| FL-05 | 04 | Enroll once, install safely and rerun without changes. |
| FL-06 | 05 | Test a real prompt, confirm trust and see a scored case. |

Stack each reviewed task on its predecessor under one epic. Each step
exercises behavior introduced by the prior step. The spec PR contains the
briefs. Local copies live in `tasks/first-live-run-feedback/`.

## Out of scope

No deployment, changes to other repos, new Codex proof adapter, automatic
hook trust, click collection, model training, or transport changes for
nightly jobs, replay and other model traffic. Retain remote host commands.
The separate CR-17 defaults work is absent from this base. Preserve explicit
opt-outs if it lands. Reconcile Nix checks with CalVer at build time.

## Open questions

None for this build. Ryan chooses the endpoint and whether to opt into
insecure transport at deployment. This plan makes no change to either.

## Epic branch

`epic-first-live-run-feedback` starts from develop after Ryan merges this spec.
