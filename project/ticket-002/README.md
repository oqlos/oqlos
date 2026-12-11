# Ticket 002: Add canonical wellmanifest information docs

- **ID**: ticket-002
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Add the canonical product documents required by the documented standard:
`docs/information/snapshot-migration.md` and
`docs/information/continuity-namespaces.md`, with `owner: oqlos/oqlos`, all
required section markers, and links from `docs/README.md`.

## Acceptance criteria

- [x] Canonical documents live under `docs/information/` with the required
  metadata, owner and section markers.
- [x] `docs/README.md` links both canonical documents.
- [x] `python3 scripts/check-docs-report.py --base 56716451307ead4422950408a54e7c77274f0137`
  passes once `scripts/check-docs-report.py` passes the trusted
  `.governance/managed-copies.json` inventory (verified locally).

## Owner prerequisites

The docs wrapper fix (`managed-copies` inventory), the
`oqlos/**` / `scripts/check-docs-report.py` ownership declarations and the
`__version__` sync are outside this docs ticket. After the owner applies them,
rebase this branch on `main`; the documentation workflow and governance gate
become green.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
