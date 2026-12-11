# Ticket 001: First wellmanifest adoption

- **ID**: ticket-001
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-11

## Goal and scope

Install the published `wellmanifest/new-project` 0.20.173 governance scaffold at
source revision `fc34cad792615dcd51cec54b410b653729afcf61` under a governance
ticket and extend the same scope with `pyproject.toml` through the standard
`bootstrap_packaging_scope` controller. The scaffold is digest-pinned by
`.governance/manifest.lock.json`; the packaging gate is declared in
`[tool.wellmanifest]` and the `wellmanifest_governance` pytest plugin.

Session execution authorization: the user's 2026-12-11 request to continue and
the explicit approval to retire the superseded integration reservation authorize
this bounded governance EDIT and its local checks.

## Acceptance criteria

- [x] AC-01: The adoption lock reports `up-to-date` for the pinned revision.
- [ ] AC-02: The governance gate passes. The pre-existing `GOV-VERSION-001`
  mismatch (`VERSION` 0.1.44 vs `oqlos/__init__.py` 0.1.43) is outside this
  governance adoption and belongs to a separate application ticket.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
