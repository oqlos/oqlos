# Ticket 003: Declare missing ownership for version and docs wrapper

- **ID**: ticket-003
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Declare the missing workstream ownership in `.governance/manifest.json`:

- `oqlos/**` → `application`
- `scripts/check-docs-report.py` → `integration`

This unblocks the `__version__` sync (application) and the docs wrapper
`managed-copies` fix (integration) under their owning workstreams.

## Acceptance criteria

- [x] `application.ownedPaths` declares `oqlos/**`.
- [x] `integration.ownedPaths` declares `scripts/check-docs-report.py`.
- [ ] Follow-up application/integration tickets can allocate these paths.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
