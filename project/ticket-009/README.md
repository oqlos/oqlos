# Ticket 009: Persist configured SVG menu as OQL configuration

- **ID**: ticket-009
- **Owner**: agent:opencode
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT

## Goal and scope

Complete the SVG menu persistence slice under the application workstream:

- `HardwareConfiguration.ui` and `ui.menu` in `oqlos.yaml`;
- `GET/PUT /api/v3/hardware/configuration/ui/menu` with system/admin authority;
- frontend `HardwareApi.getUiMenu/saveUiMenu`, `SharedNav` server fetch with
  fallback, and the admin Save-as-OQL action;
- conformance tests for the OQL/YAML/JSON round-trip and the API.

The menu follows `wellmanifest/menu` 0.1.0: SVG icons only (`currentColor`,
24x24), explicit order/groups, roles/users, click orientation, long-press
labels and server-side access enforcement.

## Acceptance criteria

- [x] `ui.menu` survives the OQL, YAML and JSON codecs.
- [x] The API reads and atomically persists the menu; writes require
  system/admin.
- [x] The frontend fetches the configured menu and the admin can save the
  current settings as OQL configuration.
- [x] The standard checker reports the `oqlos.yaml` `ui.menu` as conformant.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
