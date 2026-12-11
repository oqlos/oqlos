# Ticket 006: Bump root VERSION and dependency pins

- **ID**: ticket-006
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Integration-owned half of the monorepo patch bump, paired with ticket-005:

- `VERSION` and root `pyproject.toml` version: `0.1.45`
- root dependency pins: `oqlos-core==0.2.4`, `oqlos-models==0.2.2`

## Acceptance criteria

- [x] Root carriers and pins are synchronized with ticket-005.
- [x] `./project/governance-check.sh` passes the integration scope, delivery,
  budget and architecture checks.
- [ ] `GOV-VERSION-001` clears once ticket-005 (`__version__ = 0.1.45`) and PR
  #24 (docs wrapper) land, then `main` is merged into this branch.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
