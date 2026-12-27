# Ticket 035: Support declarative CALL 'LUNG' TABLE/COLUMN/ROW/END directives in OQL adapter

- **ID**: ticket-035
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-27

## Goal and scope

Fixes the `Test` CI failure on `main` (`52025574531`) where `tests/test_oql_scenarios.py` failed with `Nieznane makro: LUNG` on `lung-al-nc-sc.oql` and `lung-observation-nc-sc.oql`. Validates the four declarative Connect Scenario `CALL 'LUNG'` forms (`TABLE`, `COLUMN`, `ROW`, `END`) from `oql-scenario/tests/test_lung_observation.py` and lowers valid directives to `kind="log"` without inventing hardware actuation; malformed directives fail closed as `kind="error"`. User-defined `MACRO LUNG` blocks continue to take precedence.

## Acceptance criteria

- [x] AC-01: `tests/test_oql_scenarios.py` (including `lung-al-nc-sc.oql` and `lung-observation-nc-sc.oql`) and `tests/test_oql_parser_v3.py` pass dry-run and validate; malformed `CALL 'LUNG'` directives yield `kind="error"`.
- [x] AC-02: `PYTHONDONTBYTECODE=1 ./project/governance-check.sh` passes with 0 errors and 0 warnings.
