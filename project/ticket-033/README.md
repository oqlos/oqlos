# Ticket 033: Isolate HUI profile lookup from sibling oql-scenario in tests

- **ID**: ticket-033
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-26

## Goal and scope

Unit tests in `oqlos/oqlos` silently loaded sibling `../oql-scenario/layers/hardware/hui-profiles.oql` (`valve-7`, `head-inflate=["valve-2"]`, `head-deflate=["valve-3"]`) via `_scenarios_roots()`, causing `tests/firmware/test_hui_actions.py` to fail against repo defaults without changing any physical defaults. Follow the existing `_isolate_control_sources` pattern in `tests/conftest.py` by pointing `OQLOS_HUI_PROFILES_OQL` to a nonexistent path per test and clearing the profile cache.

## Acceptance criteria

- [x] AC-01: `tests/conftest.py` isolates `OQLOS_HUI_PROFILES_OQL` per test and clears cache before/after yield; no hardware default files are modified.
- [x] AC-02: `tests/firmware/test_hui_actions.py`, `tests/firmware/test_hui_profiles_oql.py`, and `tests/firmware/test_hui_profile_source_api.py` pass deterministically even with sibling `oql-scenario` present.
- [x] AC-03: `./project/governance-check.sh` reports `GOV-PASS`.
