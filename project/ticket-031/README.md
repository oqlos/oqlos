# Ticket 031: Refresh uv.lock for pinned uv==0.11.9 check

- **ID**: ticket-031
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-26

## Goal and scope

Refresh `uv.lock` with the exact CI-pinned `uv==0.11.9` so `static-analysis / Validate dependency lock` (`uv lock --check`) matches the current workspace package versions (`oqlos` 0.1.45, `oqlos-core` 0.2.4, `oqlos-models` 0.2.2).

## Acceptance criteria

- [x] AC-01: `uvx --from uv==0.11.9 uv lock --check` passes cleanly.
- [x] AC-02: `./project/governance-check.sh` passes (`GOV-PASS`).
