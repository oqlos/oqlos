# Ticket 004: Pass trusted managed-copies inventory in docs wrapper

- **ID**: ticket-004
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Pass the trusted `.governance/managed-copies.json` inventory from
`scripts/check-docs-report.py` into the pinned documentation adapter. Without
it the validator treats the standard-managed `.governance/docs` copies as
canonical product documents and every PR's documentation check fails.

## Acceptance criteria

- [x] `scripts/check-docs-report.py` loads the managed-copies inventory when present.
- [x] `python3 scripts/check-docs-report.py --base 4ec7e8048ff4caef78f84aa150ab25a2fddd4c3b`
  reports `ok: true` with all managed copies verified.
- [ ] The documentation workflow passes on the PR (the governance gate still
  reports the pre-existing `GOV-VERSION-001` until the version ticket lands).

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
