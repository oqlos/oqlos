# Ticket 029: Preserve exception chaining in GPIO driver and firmware executor B904

- **ID**: ticket-029
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: PUBLICATION
- **Created**: 2026-12-26

## Goal and scope

Preserve explicit exception chaining (`B904`) for all 3 findings in `oqlos/oqlos`: `oqlos/hardware/drivers/gpio.py` (2) and `packages/oqlos-core/src/oqlos/core/_firmware_executor.py` (1). Repo `B904` reduced from 3 to 0.

`SESSION_EXECUTION_AUTHORIZATION`: Autonomous continuation (`"kontynuuj"`) performing verified `B904` cleanup in `oqlos/oqlos`. Protected publication only.

## Acceptance criteria

- [x] AC-01: `ruff check --select B904 .` passes across the repository with 0 errors (3 -> 0).
- [x] AC-02: `python3 -m py_compile`, `pytest`, and `./project/governance-check.sh --no-cache` / `--actor ci` pass.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.

<!-- ticket-radar:start -->
## Ticket Radar

Initial planned-scope estimate; advisory only, not execution or merge approval.

| Measure | Initial assessment |
| --- | --- |
| Impact score | 52/100 |
| Complexity | M |
| Estimated effort | 51 min |
| Planning budget | 30 min |
| Split recommended | yes |

Diagnostics: RADAR-ACCEPTANCE-MISSING, RADAR-BUDGET-EXCEEDED.
<!-- ticket-radar:end -->
