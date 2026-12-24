"""Tests for synthetic v6 AST parity fixture (OQ-02)."""

from oqlos.core.ast_parity_fixture import (
    AST_PARITY_SCHEMA,
    SYNTHETIC_V6_OQL_SAMPLE,
    evaluate_ast_parity,
    extract_python_v6_block_roles,
)


def test_python_runtime_distinguishes_task_and_test_step_while_missing_ts_fails_closed():
    py_res = extract_python_v6_block_roles(SYNTHETIC_V6_OQL_SAMPLE)
    assert py_res["oql_version"] == 6
    assert py_res["errors"] == []
    assert [(b["name"], b["normalized_type"], b["source_type"]) for b in py_res["blocks"]] == [
        ("Warmup", "GOAL", "TASK"),
        ("Check pressure", "GOAL", "TEST_STEP"),
    ]

    report = evaluate_ast_parity()
    assert report["schema"] == AST_PARITY_SCHEMA
    assert report["python_status"] == "PASS"
    assert report["ts_status"] == "NOT_RUN_NO_TS_RUNTIME"
    assert report["status"] == "UNAVAILABLE_NO_TS_PARSER"
    assert report["parity_pass"] is False


def test_missing_corpus_never_reports_pass():
    assert evaluate_ast_parity(corpus_available=False)["status"] == "MISSING_CORPUS"
    assert evaluate_ast_parity(source_text="   ")["parity_pass"] is False


def test_matching_ts_blocks_pass_and_collapsed_ts_blocks_mismatch():
    matching_ts = [
        {"name": "Warmup", "source_type": "TASK"},
        {"name": "Check pressure", "source_type": "TEST_STEP"},
    ]
    passed = evaluate_ast_parity(ts_blocks=matching_ts, ts_runtime_available=True)
    assert passed["status"] == "PASS"
    assert passed["parity_pass"] is True

    collapsed_ts = [
        {"name": "Warmup", "source_type": "GOAL"},
        {"name": "Check pressure", "source_type": "GOAL"},
    ]
    mismatch = evaluate_ast_parity(ts_blocks=collapsed_ts, ts_runtime_available=True)
    assert mismatch["status"] == "PARITY_MISMATCH"
    assert mismatch["parity_pass"] is False
    assert mismatch["ts_status"] == "FAIL"
