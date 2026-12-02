---
adr-id: ADR-0002
status: accepted
date: 2026-12-02
components: [collector, nix]
tags: [collection, ssh, rsync]
decision-makers: [Ryan Balch]
related-adrs: []
supersedes: []
superseded-by: []
---

# ADR-0002: Use pull from brain-dongle for collection, not push from hosts

## Summary (Y-Statement)

In the context of collecting agent transcripts and atuin history from Ryan's machines,
facing hosts that would each need Nix, a Home Manager module, config and a passwordless key into brain-dongle,
we decided for brain-dongle pulling each host over ssh as ryan, with ryan's own keys and ssh config,
and against every host pushing on its own timer (M1 as built, v0.1.x),
to achieve one place that runs, configures and alerts on collection, with nothing installed on hosts,
accepting that a host must accept inbound ssh (directly or through a reverse tunnel brain-dongle controls)
and that atuin is copied raw and checked on brain-dongle rather than snapshotted on the host.

## Context and Problem Statement

M1 (`docs/specs/m1-collector.md`) shipped push: an HM module ran `bdongle ship` nightly on
every host. The brainstorm chose push because laptops sleep and cloud boxes cannot be
reached (`docs/grill.md`, round 2). Wiring it showed the costs: every box needs Nix and this
flake, the job shows up on those boxes, and each needs a passwordless key into brain-dongle,
which Ryan does not want on corporate machines. A sleeping laptop also cannot push or alert;
brain-dongle can alert that it was unreachable.

## Decision Drivers

* Nothing installed or configured on hosts beyond the ssh access ryan already has.
* No host holds a credential into brain-dongle.
* One place to schedule, log and alert.
* Sleeping and unreachable boxes still get collected and are reported with a cause.

## Considered Options

1. **Pull from brain-dongle** over ssh as ryan, hourly 01:00–06:00.
2. **Push from each host** (as built): HM module, user timer, key into brain-dongle.
3. **Hybrid**: pull where reachable, push where not.
4. **Pull with a dedicated key** forced to `rrsync -ro` on each host: narrower access, but one more key and one config line per host.

## Decision Outcome

Chosen option: **"Pull from brain-dongle"**, because it meets every driver. Unreachable boxes
are handled by hourly retries for sleepers and, later, reverse ssh tunnels that brain-dongle
controls (already used by sparq-lappy). Hybrid keeps both code paths for no host that needs it today. Ryan keeps his own ssh working to every box anyway, so a dedicated key adds per-host setup for little gain on his own machines.

### Consequences

* Good, because hosts install nothing and the HM shipper module goes away.
* Good, because every attempt is recorded, so alerts say why a host is silent.
* Bad, because a host must accept inbound ssh, and the job carries ryan's full ssh access (no more than his shell on brain-dongle already has).
* Bad, because remote atuin is a raw db + WAL copy that a write mid-transfer can tear; an
  integrity check, one retry and the next night cover it.

## Implementation Guidance

* **Affected paths:** `src/brain_dongle/pull.py`, `src/brain_dongle/commands/pull.py`, `nix/nixos-ingest.nix`
* **Pattern:** brain-dongle reads hosts; the inbox layout and `_ship.json` stay, so ingest does not change.
* **Anti-pattern:** a host-side timer, package or key into brain-dongle.

## More Information

Spec: `docs/specs/m1-pull.md`. Supersedes the push part of `docs/specs/m1-collector.md`.
