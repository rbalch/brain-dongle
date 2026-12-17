# Date-based releases

**TL;DR** After [#168](https://github.com/rbalch/brain-dongle/pull/168), Ryan still
chooses when to release and merges the PR. GitHub builds both Linux packages,
tags the merge commit and publishes notes. No one edits a version for each release.

## Goal

Identify a running build by date and commit. Catch Linux build failures before
Ryan merges. Let him retry publication without creating a second release.

## Approach

1. On Ryan's request, cut `release-YYYY-MM-DD` from the fetched `develop` tip.
   Use the UTC cut date and append `b`, `c`, etc. for repeat cuts. Open a PR
   into `main` with the landed work, operator steps and rule changes. Fix it
   through PRs to the frozen branch. Bring fixes back to `develop` by PR.
   Ryan merges the release with a merge commit after checks pass.
2. Keep the current `make check` triggers. Move Nix CI to `release.yml`.
   On PRs into `main` and pushes there, run `nix build`, `nix flake check`
   and verify `bdongle --version` on native x86_64-linux and aarch64-linux.
   PRs only build. A failed build on either system blocks publication.
3. Stamp the Nix package and Python distribution with the commit's UTC date
   (`2026.12.9`). The CLI prints `bdongle 2026.12.9 (abc1234)`. Pull heartbeats
   carry the same value without the command name. Use flake metadata so builds
   need no tags or Git checkout. Use `0.0.0.dev0` for source installs and
   builds without a clean revision. Keep old heartbeat rows readable.
4. Only the publish job on a push to `main` gets write access. After both
   builds, fetch full history and tags. Use the pushed SHA's UTC committer
   date, regardless of branch date or retry time. Tag it `v2026.12.9`, then
   use the first free suffix from `.2` for another commit that day. The short
   revision distinguishes same-day builds before CI assigns a suffix.
5. Publish a GitHub release with generated notes and no uploaded binaries.
   Reuse an existing date tag on that SHA. Skip a published release and
   recover a missing release against the same tag. Fail on lookup errors or
   conflicting targets. Never move tags. Serialize main runs and let the
   current run finish. Wait for publication before merging another release.
   Check the release and tag SHA before updating a box from main.

## Decisions

- Keep the frozen branch and main-only NixOS source per
  `P-1204-release-from-a-frozen-dated-branch` and
  `P-1202-nixos-builds-braindongle-from-main-only`.
- Ryan chose release-only Nix CI for faster routine checks. A Nix failure can
  first surface on the release PR. See `P-1217-build-and-tag-releases-on-main`
  (pending). Keep the Python and governance checks on every PR.
- Use Usenaut's tag and build formats. Keep the same release instructions
  for Claude and Codex. The first release PR with this workflow tests the
  builds. Only its merge can prove live publication.

## Out of scope

Changing #168, old tags, deployment, branch protection, new caches, PyPI,
binary uploads and changes in other repos. No database migration.

## Tasks

| ID | Work | Needs | Try it |
|---|---|---|---|
| CV-01 | Stamp package, CLI and heartbeat | None | Compare the built CLI with the commit date and revision. |
| CV-02 | Preview the tag | None | Run `python3 scripts/release-tag.py` without writing a tag. |
| CV-03 | Build, publish and update the release guide | CV-01, CV-02 | Rehearse publication and retries with fake GitHub calls. |

CV-01 and CV-02 can run in parallel. CV-03 checks both outputs together.
Reconcile any version bump from #168 before landing. Keep its other changes.

## Open questions

None. Ryan owns the first release request and merge after the switch.

## Epic branch

Cut `epic-calver` from `develop` after Ryan approves and merges this spec.
Task PRs target the epic. Ryan merges the landing PR into `develop`.
