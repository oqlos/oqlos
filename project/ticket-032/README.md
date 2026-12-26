# Ticket 032: Close 29 merged tickets and ignore CI checkout packages

- **ID**: ticket-032
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-26

## Goal and scope

Close the 29 already-merged tickets (`ticket-001`..`ticket-023`, `ticket-025`..`ticket-028`, `ticket-030`, `ticket-031`) by updating their README status from `IN_PROGRESS` to `DONE` while leaving `ticket-029` (active lease until `2026-12-26T21:46:25Z`) untouched, and add `/packages/pimodbus/` and `/packages/oql-scenario/` to `.gitignore` so external CI checkouts in `.github/workflows/test.yml` do not trip `GOV-TICKET-005` during `pytest`.

## Acceptance criteria

- [x] AC-01: All 29 verified-merged ticket READMEs are marked `DONE` and `ticket-029` remains untouched.
- [x] AC-02: `git check-ignore -v packages/pimodbus/ packages/oql-scenario/` matches `.gitignore`.
- [x] AC-03: `./project/governance-check.sh` passes (`GOV-PASS`).

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | L |
| Estimated effort | 127 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
