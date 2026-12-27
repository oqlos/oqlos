"""Smoke tests — dry-run every OQL scenario through the interpreter.

Validates that every .oql file in the oqlos scenarios directory parses
and dry-runs without errors.  These tests do NOT require live hardware.
"""
from __future__ import annotations

import glob
import os
from pathlib import Path

import pytest

from oqlos.core.interpreter import OqlInterpreter

SCENARIOS_DIR = Path(
    os.environ.get(
        "OQLOS_SCENARIOS_DIR",
        Path(__file__).resolve().parents[2] / "oql-scenario",
    )
)
EXAMPLES_DIR = SCENARIOS_DIR / "examples"


def _collect(directory: Path, ext: str = "*.oql") -> list[str]:
    """Collect scenario files from a directory."""
    if not directory.is_dir():
        return []
    return sorted(glob.glob(str(directory / ext)))


OQL_SCENARIOS = _collect(SCENARIOS_DIR)
OQL_EXAMPLES = _collect(EXAMPLES_DIR)


@pytest.mark.parametrize(
    "path",
    OQL_SCENARIOS,
    ids=[os.path.basename(p) for p in OQL_SCENARIOS],
)
def test_oql_scenario_dryrun(path: str) -> None:
    """Each OQL scenario must dry-run without failures."""
    interp = OqlInterpreter(mode="dry-run", quiet=True)
    result = interp.run_file(path)
    assert result.ok, (
        f"{os.path.basename(path)}: {result.failed} failed, "
        f"errors={result.errors}"
    )
    # system.oql is the declarative composition root (CONFIG/HARDWARE/EVENT),
    # so it intentionally has no executable TASK/GOAL steps.
    if Path(path).name == "system.oql":
        assert result.steps == []
    else:
        assert result.passed > 0, f"{os.path.basename(path)}: no steps passed"


@pytest.mark.parametrize(
    "path",
    OQL_EXAMPLES,
    ids=[os.path.basename(p) for p in OQL_EXAMPLES],
)
def test_oql_example_dryrun(path: str) -> None:
    """Each OQL config example must dry-run without failures."""
    interp = OqlInterpreter(mode="dry-run", quiet=True)
    result = interp.run_file(path)
    assert result.ok, (
        f"{os.path.basename(path)}: {result.failed} failed, "
        f"errors={result.errors}"
    )


@pytest.mark.parametrize(
    "path",
    OQL_SCENARIOS,
    ids=[os.path.basename(p) for p in OQL_SCENARIOS],
)
def test_oql_scenario_validate(path: str) -> None:
    """Each active OQL scenario must parse and validate without warnings."""
    interp = OqlInterpreter(mode="validate", quiet=True)
    result = interp.run_file(path)
    assert not result.errors, (
        f"{os.path.basename(path)}: validation errors: {result.errors}"
    )
    assert not result.warnings, (
        f"{os.path.basename(path)}: semantic warnings: {result.warnings}"
    )


def test_call_lung_declarative_directives_dryrun_and_reject_invalid() -> None:
    """Valid CALL 'LUNG' directives lower as declarative logs; invalid ones fail closed."""
    from oqlos.core._oql_adapter import parse_flat_oql

    valid = (
        "TASK:\n"
        "  CALL 'LUNG' TABLE 't' LABEL 'Title' EVERY '200 ms' MOTION 'AL'\n"
        "  CALL 'LUNG' COLUMN 'nc-min' LABEL 'NC min' MIN 'nc_sensor' UNIT 'mbar'\n"
        "  CALL 'LUNG' ROW 'first' LABEL 'Window 1' FOR '6 s'\n"
        "  CALL 'LUNG' ROW 'second' LABEL 'Window 2'\n"
        "  CALL 'LUNG' END\n"
    )
    cdoc = parse_flat_oql(valid)
    actions = cdoc.goals[0].steps[0].actions
    assert [a.kind for a in actions] == ["log"] * 5

    for bad in (
        "TASK:\n  CALL 'LUNG' BOGUS\n",
        "TASK:\n  CALL 'LUNG' END 'extra'\n",
        "TASK:\n  CALL 'LUNG' COLUMN 'c' LABEL 'C' UNKNOWN 's' UNIT 'bar'\n",
    ):
        bad_actions = parse_flat_oql(bad).goals[0].steps[0].actions
        assert bad_actions[0].kind == "error"
        assert "LUNG" in bad_actions[0].args
