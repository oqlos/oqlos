# Ticket 036: Add read-only OQL vs typed contract configuration boundary tests

- **ID**: ticket-036
- **Owner**: antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-29
- **Authorization**: `SESSION_EXECUTION_AUTHORIZATION` (user request `kontynuuj, do zadan operacyjnych uzywaj cotutorial`)

## Goal and scope

Add read-only boundary tests (`tests/test_contract_oql_boundary.py`) covering
Scope Ecosystem Atlas r6.50/r6.53 Contract-Configuration proposal
`oqlos/oqlos/atlas-contract-oql-boundary`. Reuses live canonical
`oqlos.core.interpreter.OqlInterpreter`, `oqlos.core.oql_document.parse_oql_document`,
`oqlos.core.oql_document.validate_oql_document`, and
`oqlos.models.dsl_models.OqlDocument` with zero changes to `oqlos/` runtime code
and zero duplicated DSL parsers.

## Acceptance criteria

- [ ] AC-01: Pinned synthetic `fabless.contract-config/v1-draft` compiles to a bounded read-only `VERSION: 5` OQL scenario that validates cleanly (`validate_oql_document(doc) == []`) and runs in `OqlInterpreter(mode="dry-run", quiet=True)` without disk mutations or execution authority.
- [ ] AC-02: All 9 `("pl", "de", "en") x ("dark", "white", "warm")` render profiles share an identical canonical semantic SHA-256 hash.
- [ ] AC-03: Unknown/unpinned contract schema (`v99`), smuggled authority flags (`execution_authority: true`, `paid_renewal_automatic: true`, `paid_boost: true`), and malformed OQL garbage fail closed without granting effect or payment authority.

## Tracking boundary

This directory contains the minimal reviewed intent. Optional participant prose
and raw command logs are not required delivery output.
