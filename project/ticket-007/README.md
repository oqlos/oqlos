# Ticket 007: Bump OqlOS package components to 0.2.4/0.2.2

- **ID**: ticket-007
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Application-owned half of the monorepo patch bump, paired with ticket-006:

- `oqlos/__init__.py`: `0.1.45`
- `packages/oqlos-core`: `0.2.4` (pin `oqlos-models==0.2.2`)
- `packages/oqlos-models`: `0.2.2`

## Acceptance criteria

- [x] Application component versions and package pins are synchronized.
- [x] `./project/governance-check.sh` passes the application scope, delivery,
  budget and architecture checks.
- [ ] `GOV-VERSION-001` clears once the integration root carrier ticket-006
  (`VERSION 0.1.45`) lands; then `main` is merged into this branch.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
