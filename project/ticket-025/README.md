# Ticket 025: Lazy-load oqlos.tools.cql_cli exports for offline formatting

- **ID**: ticket-025
- **Owner**: unresolved:human
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-22

## Goal and scope

Lazy-load backward-compatible package exports in `oqlos/tools/cql_cli/__init__.py`
so importing pure submodules such as `oqlos.tools.cql_cli.formatting` no longer
eagerly pulls in `oqlos.core.interpreter`, `oqlos.tools.hardware_diagnose.health`,
`commands`, `preflight`, or optional `hardware_client` dependencies.

Addresses the upstream import chain surfaced by `PLF-28424` (note: PyPI `oqlos`
remains on `0.1.27`; publishing a new release and updating `autogrammar/oql`
remain separate steps).

## Acceptance criteria

- [x] AC-01: `from oqlos.tools.cql_cli.formatting import canonicalize_oql_text` succeeds in a subprocess with `hardware_client`, `oqlos.core.interpreter`, and `oqlos.tools.hardware_diagnose.health` blocked (`None` in `sys.modules`), without importing `commands` or `preflight`.
- [x] AC-02: Existing `oqlos.tools.cql_cli` monkeypatch hooks and `main()` entry point remain intact (`tests/test_cql_cli.py`, `tests/test_oql_public_runtime_api.py`, `tests/test_preflight_analog_input.py`).
- [x] AC-03: `standards/tests` (`12/12 OK`), `ruff --select F821,F811`, and `./project/governance-check.sh` pass.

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
