# SPDX-License-Identifier: Apache-2.0
"""Read-only boundary tests between typed contract configuration and OQL runtime.

Covers Scope Ecosystem Atlas r6.50/r6.53 proposal
``oqlos/oqlos/atlas-contract-oql-boundary`` using canonical ``oqlos`` symbols
without modifying runtime code or duplicating the OQL parser/interpreter.
"""

from __future__ import annotations

import copy
import hashlib
import json
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from oqlos.core.interpreter import OqlInterpreter
from oqlos.core.oql_document import parse_oql_document, validate_oql_document
from oqlos.models.dsl_models import OqlDocument

PINNED_CONTRACT_SCHEMA = "fabless.contract-config/v1-draft"
LOCALES = ("pl", "de", "en")
THEMES = ("dark", "white", "warm")


def _synthetic_contract(*, language: str = "en", theme: str = "white") -> dict[str, Any]:
    return {
        "schema": PINNED_CONTRACT_SCHEMA,
        "status": "SYNTHETIC_ONLY",
        "contract_id": "synthetic:provider-trial",
        "revision": 1,
        "effective_from": "2027-01-01T00:00:00Z",
        "effective_until": "2027-04-01T00:00:00Z",
        "offer_ref": "urn:fabless:offer:trial:v1",
        "legal_policy_ref": None,
        "plan_id": "trial-90d",
        "pricing": {
            "currency": "PLN",
            "trial_fee_minor": 0,
            "paid_renewal_automatic": False,
        },
        "next_plan_options": ["free-limited", "pro", "inactive"],
        "free_limited": {
            "orders_per_30_days": 3,
            "status": "PROPOSED_LIMIT",
        },
        "consent": {
            "marketing": "NOT_GRANTED",
            "paid_change": "EXPLICIT_ACCEPTANCE_REQUIRED",
        },
        "ranking": {
            "paid_boost": False,
            "quality_evidence_required": True,
        },
        "render_profile": {
            "languages": [language],
            "themes": [theme],
            "component_refs": [],
        },
        "production_gate": "HOLD",
        "execution_authority": False,
    }


def _validate_contract_boundary(contract: dict[str, Any]) -> None:
    if contract.get("schema") != PINNED_CONTRACT_SCHEMA:
        raise ValueError(f"UNPINNED_CONTRACT_SCHEMA: {contract.get('schema')!r}")
    if contract.get("execution_authority") is not False:
        raise ValueError("EXECUTION_AUTHORITY_FORBIDDEN")
    if contract.get("production_gate") != "HOLD":
        raise ValueError("PRODUCTION_GATE_MUST_BE_HOLD")
    pricing = contract.get("pricing")
    if not isinstance(pricing, dict) or pricing.get("paid_renewal_automatic") is not False:
        raise ValueError("AUTO_PAID_RENEWAL_FORBIDDEN")
    ranking = contract.get("ranking")
    if not isinstance(ranking, dict) or ranking.get("paid_boost") is not False:
        raise ValueError("PAID_RANK_BOOST_FORBIDDEN")


def _semantic_contract_hash(contract: dict[str, Any]) -> str:
    semantic = {k: v for k, v in contract.items() if k != "render_profile"}
    canonical = json.dumps(semantic, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compile_read_only_oql_query(contract: dict[str, Any]) -> str:
    _validate_contract_boundary(contract)
    digest = _semantic_contract_hash(contract)
    return (
        "VERSION: 5\n"
        f"SCENARIO: Contract boundary check {contract['contract_id']}\n"
        "TASK:\n"
        "  NAME 'Read-only contract invariants'\n"
        f"  LOG 'schema={contract['schema']} plan={contract['plan_id']} sha={digest[:12]}'\n"
        "  LOG 'execution_authority=false production_gate=HOLD'\n"
    )


def test_pinned_contract_read_only_oql_query_runs_in_dry_run_without_duplicating_dsl(
    tmp_path: Path,
) -> None:
    contract = _synthetic_contract()
    source = _compile_read_only_oql_query(contract)

    document = parse_oql_document(source, "contract-boundary.oql")
    assert isinstance(document, OqlDocument)
    assert validate_oql_document(document) == []

    before_files = list(tmp_path.iterdir())
    result = OqlInterpreter(mode="dry-run", quiet=True).run(source)
    after_files = list(tmp_path.iterdir())

    assert result.ok is True
    assert after_files == before_files
    assert contract["execution_authority"] is False
    assert contract["production_gate"] == "HOLD"


def test_locale_and_theme_render_profile_do_not_change_semantic_contract_hash() -> None:
    hashes: set[str] = set()
    for language, theme in product(LOCALES, THEMES):
        contract = _synthetic_contract(language=language, theme=theme)
        source = _compile_read_only_oql_query(contract)
        doc = parse_oql_document(source, f"contract-{language}-{theme}.oql")
        assert isinstance(doc, OqlDocument)
        assert validate_oql_document(doc) == []
        hashes.add(_semantic_contract_hash(contract))

    assert len(hashes) == 1


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        (lambda c: c.__setitem__("schema", "fabless.contract-config/v99"), "UNPINNED_CONTRACT_SCHEMA"),
        (lambda c: c.__setitem__("execution_authority", True), "EXECUTION_AUTHORITY_FORBIDDEN"),
        (lambda c: c.__setitem__("production_gate", "OPEN"), "PRODUCTION_GATE_MUST_BE_HOLD"),
        (lambda c: c["pricing"].__setitem__("paid_renewal_automatic", True), "AUTO_PAID_RENEWAL_FORBIDDEN"),
        (lambda c: c["ranking"].__setitem__("paid_boost", True), "PAID_RANK_BOOST_FORBIDDEN"),
    ],
)
def test_unsupported_contract_versions_and_smuggled_authority_rejected_fail_closed(
    mutator: Any, expected_code: str
) -> None:
    contract = copy.deepcopy(_synthetic_contract())
    mutator(contract)
    with pytest.raises(ValueError, match=expected_code):
        _compile_read_only_oql_query(contract)


def test_unsupported_oql_garbage_fails_validation() -> None:
    # Live oqlos runtime reports structural errors via validate_oql_document.
    doc = parse_oql_document("NOT_A_KEYWORD {{{ }}}\n", "invalid-contract.oql")
    errors = validate_oql_document(doc)
    assert errors == ["No SCENARIO name or GOAL blocks found"]


def test_dry_run_query_boundary_never_grants_effect_or_payment_authority() -> None:
    contract = _synthetic_contract()
    digest = _semantic_contract_hash(contract)
    source = (
        "GOAL: Verify contract boundary read-only\n"
        f"  LOG 'digest={digest}'\n"
        "  SHELL_EXPORT 'EXECUTION_AUTHORITY' 'false'\n"
        "  SHELL_EXPORT 'PRODUCTION_GATE' 'HOLD'\n"
        "  SHELL_EXPORT 'PAYMENT_AUTHORITY' 'false'\n"
    )
    interp = OqlInterpreter(mode="dry-run", quiet=True)
    result = interp.run(source)

    assert result.ok is True
    assert interp.vars.get("shell_exports") == {
        "EXECUTION_AUTHORITY": "false",
        "PRODUCTION_GATE": "HOLD",
        "PAYMENT_AUTHORITY": "false",
    }
