"""IF_DELTA_IN: v6 TEST_STEP criterion checking |p(t) - p0| over a time window."""

from __future__ import annotations

import pytest
from oqlos.core import _interpreter_actions
from oqlos.core.base import StepStatus
from oqlos.core.interpreter import OqlInterpreter
from oqlos.core.oql_parser import parse_oql
from oqlos.models.dsl_models import OqlAction

SCENARIO = """VERSION: 6
SCENARIO: Szczelność maski
TEST_STEP:
  NAME 'Test szczelności'
  SET 'PUMP' 'off'
  IF_DELTA_IN 'PI1' '<' '1.0 mbar' '10.0 s'
  VAL 'PI1' 'bool'
  PASS 'PI1' 'Zmiana ciśnienia poniżej 1.0 mbar'
  FAIL 'PI1' 'Zmiana ciśnienia przekroczyła 1.0 mbar'
"""


def _if_delta_in(rest: str):
    doc = parse_oql(
        f"VERSION: 6\nTEST_STEP:\n  NAME 'a'\n  IF_DELTA_IN {rest}\n"
        "  VAL 'PI1' 'bool'\n  PASS 'PI1' 'ok'\n  FAIL 'PI1' 'nok'\n"
    )
    cmds = [cmd for block in doc.goals() for cmd in block.cmds if cmd.cmd == "IF_DELTA_IN"]
    return doc, cmds


def test_if_delta_in_parses_valid_forms() -> None:
    doc = parse_oql(SCENARIO)
    assert doc.errors == []
    cmd = next(c for b in doc.goals() for c in b.cmds if c.cmd == "IF_DELTA_IN")
    assert cmd.args == {
        "sensor": "PI1",
        "operator": "<",
        "threshold": 1,
        "unit": "mbar",
        "window_ms": 10000,
        "window_s": 10.0,
        "every_ms": 500,
    }

    doc2, cmds2 = _if_delta_in("'PI1' > '1mbar' '10s' EVERY '200 ms'")
    assert doc2.errors == []
    assert cmds2[0].args["operator"] == ">"
    assert cmds2[0].args["threshold"] == 1
    assert cmds2[0].args["unit"] == "mbar"
    assert cmds2[0].args["window_ms"] == 10000
    assert cmds2[0].args["every_ms"] == 200

    doc3, cmds3 = _if_delta_in("'PI1' '≤' '1,5 mbar' '300 ms'")
    assert doc3.errors == []
    assert cmds3[0].args["operator"] == "<="
    assert cmds3[0].args["threshold"] == 1.5
    assert cmds3[0].args["every_ms"] == 300


@pytest.mark.parametrize(
    ("rest", "message"),
    [
        ("'PI1' '<' '1.0 mbar'", "IF_DELTA_IN wymaga"),
        ("'PI1' '=' '1.0 mbar' '10 s'", "operatora"),
        ("'PI1' '<' '0 mbar' '10 s'", "dodatniego progu"),
        ("'PI1' '<' '-1 mbar' '10 s'", "dodatniego progu"),
        ("'PI1' '<' '1 mbar' '0 s'", "dodatniego czasu"),
        ("'PI1' '<' '1 mbar' '1 s' EVERY '2 s'", "EVERY nie może"),
    ],
)
def test_if_delta_in_rejects_malformed_lines(rest: str, message: str) -> None:
    doc, _ = _if_delta_in(rest)
    assert any(message in error for error in doc.errors), doc.errors


def test_if_delta_in_is_forbidden_in_v6_task() -> None:
    doc = parse_oql(
        "VERSION: 6\nTASK:\n  NAME 'a'\n  IF_DELTA_IN 'PI1' '<' '1.0 mbar' '10.0 s'\n"
    )
    assert any("użyj TEST_STEP" in error for error in doc.errors), doc.errors


def test_if_delta_in_dry_run_is_simulated_and_sets_bool_val() -> None:
    interp = OqlInterpreter(mode="dry-run", quiet=True)
    result = interp.run(SCENARIO)
    assert result.ok is True, interp.errors
    assert interp.vars.get("PI1") is True


class _FakeInterp:
    mode = "execute"
    _skip_waits = False

    def __init__(self, readings: list[float | None], refresh_errors: list[str | None] | None = None) -> None:
        self.readings = list(readings)
        self.refresh_errors = list(refresh_errors or [])
        self.sensor_values: dict[str, float] = {}
        self.sensor_refresh_error: str | None = None
        self.errors: list[str] = []
        self.refreshes = 0
        self._oql_delta_results: dict[str, bool] = {}
        self.vars = _VarStore()
        self.out = type("O", (), {"step": lambda *_: None, "warn": lambda *_: None, "error": lambda *_: None})()

    def _refresh_sensors_from_firmware(self) -> None:
        self.refreshes += 1
        self.sensor_refresh_error = self.refresh_errors.pop(0) if self.refresh_errors else None
        if self.readings:
            val = self.readings.pop(0)
            if val is not None:
                self.sensor_values["PI1"] = val

    @staticmethod
    def _coerce_float(value):
        return None if value is None else float(value)


class _VarStore:
    def __init__(self) -> None:
        self._data: dict[str, object] = {}

    def set(self, k: str, v: object) -> None:
        self._data[k] = v

    def get(self, k: str):
        return self._data.get(k)


def _run_delta_in(
    interp: _FakeInterp,
    monkeypatch,
    operator: str = "<",
    threshold: float = 1.0,
    window_ms: int = 2000,
    every_ms: int = 500,
) -> StepStatus:
    clock = {"t": 0.0}
    monkeypatch.setattr(_interpreter_actions.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(_interpreter_actions, "_wait_until_sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    act = OqlAction(
        kind="if_delta_in",
        target="PI1",
        args=f"{operator}|{threshold}|{window_ms}|{every_ms}|mbar",
        raw="IF_DELTA_IN ...",
    )
    return _interpreter_actions.ACTION_HANDLERS["if_delta_in"](interp, act)


def test_if_delta_in_lt_passes_full_window_for_vacuum_and_overpressure(monkeypatch) -> None:
    interp = _FakeInterp([-10.0, -9.8, -9.6, -9.5, -9.5])
    assert _run_delta_in(interp, monkeypatch) == StepStatus.PASSED
    assert interp._oql_delta_results["PI1"] is True
    assert interp.vars.get("PI1") is True

    interp_pos = _FakeInterp([10.0, 9.8, 9.5, 9.4, 9.3])
    assert _run_delta_in(interp_pos, monkeypatch) == StepStatus.PASSED
    assert interp_pos._oql_delta_results["PI1"] is True


def test_if_delta_in_lt_fails_early_on_breach_and_boundary(monkeypatch) -> None:
    interp = _FakeInterp([-10.2, -9.2, -8.0])
    assert _run_delta_in(interp, monkeypatch) == StepStatus.FAILED
    assert interp.refreshes == 2
    assert interp._oql_delta_results["PI1"] is False
    assert interp.vars.get("PI1") is False
    assert interp.errors


def test_if_delta_in_gt_passes_early_and_fails_on_timeout(monkeypatch) -> None:
    interp_pass = _FakeInterp([-10.0, -9.5, -8.5, -7.0])
    assert _run_delta_in(interp_pass, monkeypatch, operator=">") == StepStatus.PASSED
    assert interp_pass.refreshes == 3
    assert interp_pass._oql_delta_results["PI1"] is True

    interp_fail = _FakeInterp([-10.0, -9.8, -9.6, -9.5, -9.4])
    assert _run_delta_in(interp_fail, monkeypatch, operator=">") == StepStatus.FAILED
    assert interp_fail._oql_delta_results["PI1"] is False
    assert interp_fail.errors


def test_if_delta_in_stale_refresh_never_fabricates_pass(monkeypatch) -> None:
    interp = _FakeInterp(
        [-10.0, None, None, None, None],
        refresh_errors=[None, "adc offline", "adc offline", "adc offline", "adc offline"],
    )
    assert _run_delta_in(interp, monkeypatch) == StepStatus.FAILED
    assert interp._oql_delta_results["PI1"] is False
    assert any("firmware read failed: adc offline" in err for err in interp.errors)


def test_val_bool_reads_if_delta_in_result(monkeypatch) -> None:
    interp = _FakeInterp([-10.0, -9.8, -9.6, -9.5, -9.5])
    assert _run_delta_in(interp, monkeypatch) == StepStatus.PASSED
    val_act = OqlAction(kind="val", target="PI1", args="bool", raw="VAL 'PI1' 'bool'")
    assert _interpreter_actions.ACTION_HANDLERS["val"](interp, val_act) == StepStatus.PASSED

    interp_fail = _FakeInterp([-10.0, -8.5])
    assert _run_delta_in(interp_fail, monkeypatch) == StepStatus.FAILED
    assert _interpreter_actions.ACTION_HANDLERS["val"](interp_fail, val_act) == StepStatus.FAILED
