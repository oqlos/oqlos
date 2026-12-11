# Ticket 008: Declare ownership for UI menu configuration

- **ID**: ticket-008
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Declare the remaining application ownership required by the UI menu work:

- `frontend/**` → `application` (navigation menu, SVG icon registry, save action)
- `oqlos.yaml` → `application` (the `ui.menu` configuration section)

This unblocks the backend/frontend delivery: `HardwareConfiguration.ui`,
`GET/PUT /api/v3/hardware/configuration/ui/menu`, the `Saved as OQL` admin action
and the conformance tests.

## Acceptance criteria

- [x] `frontend/**` and `oqlos.yaml` are owned by the application workstream.
- [ ] The application ticket for the `ui.menu` implementation can allocate
  those paths and pass the governance gate.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
