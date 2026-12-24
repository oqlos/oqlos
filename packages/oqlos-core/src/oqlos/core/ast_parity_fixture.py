"""Synthetic OQL v6 AST parity fixture distinguishing TASK and TEST_STEP (OQ-02).

Evaluates the real Python OQL parser against the canonical synthetic v6 sample
and compares with TypeScript parser output only when a TS runtime is genuinely
available. Missing corpus, missing TS runtime, or missing tests never report PASS.
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable, Mapping, Sequence

from .oql_parser import parse_oql

AST_PARITY_SCHEMA = "oqlos.ast-parity-v6/v1"
REQUIRED_V6_SOURCE_TYPES: frozenset[str] = frozenset({"TASK", "TEST_STEP"})

SYNTHETIC_V6_OQL_SAMPLE = """VERSION: 6
SCENARIO: Synthetic parity v6
TASK:
  NAME Warmup
  SET pump 10 %
TEST_STEP:
  NAME Check pressure
  GET pressure
  MIN pressure 1.0 bar
  MAX pressure 2.0 bar
  PASS "ok"
  FAIL "bad"
"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_python_v6_block_roles(source_text: str) -> dict[str, Any]:
    """Parse OQL source with Python runtime and preserve source_type TASK vs TEST_STEP."""
    doc = parse_oql(source_text)
    blocks = [
        {
            "name": block.name,
            "normalized_type": block.type,
            "source_type": block.source_type,
            "commands": [cmd.cmd for cmd in block.cmds],
        }
        for block in doc.blocks
    ]
    return {
        "oql_version": doc.oql_version,
        "blocks": blocks,
        "errors": list(doc.errors),
        "warnings": list(doc.warnings),
    }


def _block_signature(blocks: Sequence[Mapping[str, Any]]) -> list[tuple[str | None, str | None]]:
    return [
        (block.get("name"), str(block["source_type"]).upper() if block.get("source_type") is not None else None)
        for block in blocks
    ]


def _distinguishes_task_and_test_step(blocks: Sequence[Mapping[str, Any]]) -> bool:
    seen = {
        str(block["source_type"]).upper()
        for block in blocks
        if block.get("source_type") is not None
    }
    return REQUIRED_V6_SOURCE_TYPES.issubset(seen)


def evaluate_ast_parity(
    *,
    source_text: str = SYNTHETIC_V6_OQL_SAMPLE,
    python_extractor: Callable[[str], dict[str, Any]] = extract_python_v6_block_roles,
    ts_blocks: Sequence[Mapping[str, Any]] | None = None,
    ts_runtime_available: bool = False,
    corpus_available: bool = True,
) -> dict[str, Any]:
    """Compare Python and optional TypeScript v6 AST role classification fail-closed."""
    if not corpus_available or not isinstance(source_text, str) or not source_text.strip():
        return {
            "schema": AST_PARITY_SCHEMA,
            "status": "MISSING_CORPUS",
            "parity_pass": False,
            "python_status": "NOT_RUN",
            "ts_status": "NOT_RUN",
            "sample_sha256": None,
            "python_blocks": [],
            "ts_blocks": None,
        }

    sample_sha256 = _sha256_text(source_text)
    py_result = python_extractor(source_text)
    py_blocks = py_result.get("blocks") or []
    py_errors = py_result.get("errors") or []
    py_ok = (
        py_result.get("oql_version") == 6
        and not py_errors
        and _distinguishes_task_and_test_step(py_blocks)
    )
    if not py_ok:
        return {
            "schema": AST_PARITY_SCHEMA,
            "status": "PYTHON_FAILED",
            "parity_pass": False,
            "python_status": "FAIL",
            "ts_status": "NOT_RUN",
            "sample_sha256": sample_sha256,
            "python_blocks": py_blocks,
            "python_errors": py_errors,
            "ts_blocks": None,
        }

    if not ts_runtime_available or ts_blocks is None:
        return {
            "schema": AST_PARITY_SCHEMA,
            "status": "UNAVAILABLE_NO_TS_PARSER",
            "parity_pass": False,
            "python_status": "PASS",
            "ts_status": "NOT_RUN_NO_TS_RUNTIME",
            "sample_sha256": sample_sha256,
            "python_blocks": py_blocks,
            "ts_blocks": None,
        }

    ts_ok = _distinguishes_task_and_test_step(ts_blocks)
    signatures_match = _block_signature(py_blocks) == _block_signature(ts_blocks)
    if ts_ok and signatures_match:
        status = "PASS"
        parity_pass = True
        ts_status = "PASS"
    else:
        status = "PARITY_MISMATCH"
        parity_pass = False
        ts_status = "FAIL"

    return {
        "schema": AST_PARITY_SCHEMA,
        "status": status,
        "parity_pass": parity_pass,
        "python_status": "PASS",
        "ts_status": ts_status,
        "sample_sha256": sample_sha256,
        "python_blocks": py_blocks,
        "ts_blocks": list(ts_blocks),
    }
