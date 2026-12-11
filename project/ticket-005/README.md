# Ticket 005: Sync package __version__ with VERSION

- **ID**: ticket-005
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Synchronize `oqlos/__init__.py` `__version__` with the authoritative `VERSION`
file (`0.1.44`), clearing `GOV-VERSION-001`.

## Acceptance criteria

- [x] `__version__` is `0.1.44`.
- [x] `./project/governance-check.sh` passes for this slice (no `GOV-VERSION-001`).
- [ ] The documentation workflow is green after PR #24 (managed-copies wrapper)
  lands; this branch rebases/merges `main` afterwards.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
