"""IF_PREDELTA_IN: IF_DELTA_IN plus a linear forecast of |Δ| at the end of the window."""

from __future__ import annotations

import pytest
from oqlos.core.base import StepStatus
from oqlos.core.interpreter import OqlInterpreter
from oqlos.core.oql_parser import parse_oql
from oqlos.models.dsl_models import OqlAction
from test_oql_if_delta_in import _FakeInterp

from oqlos.core import _interpreter_actions

SCENARIO = """VERSION: 6
SCENARIO: Szczelność maski (prognoza)
TEST_STEP:
  NAME 'Test szczelności'
  SET 'PUMP' 'off'
  IF_PREDELTA_IN 'PI1' '<' '1.0 mbar' '10.0 s'
  VAL 'PI1' 'bool'
  PASS 'PI1' 'Zmiana ciśnienia poniżej 1.0 mbar'
  FAIL 'PI1' 'Zmiana ciśnienia przekroczy 1.0 mbar'
"""


def _if_predelta_in(rest: str):
    doc = parse_oql(
        f"VERSION: 6\nTEST_STEP:\n  NAME 'a'\n  IF_PREDELTA_IN {rest}\n"
        "  VAL 'PI1' 'bool'\n  PASS 'PI1' 'ok'\n  FAIL 'PI1' 'nok'\n"
    )
    cmds = [cmd for block in doc.goals() for cmd in block.cmds if cmd.cmd == "IF_PREDELTA_IN"]
    return doc, cmds


def test_if_predelta_in_parses_like_if_delta_in() -> None:
    doc = parse_oql(SCENARIO)
    assert doc.errors == []
    cmd = next(c for b in doc.goals() for c in b.cmds if c.cmd == "IF_PREDELTA_IN")
    assert cmd.args == {
        "sensor": "PI1",
        "operator": "<",
        "threshold": 1,
        "unit": "mbar",
        "window_ms": 10000,
        "window_s": 10.0,
        "every_ms": 500,
    }
    doc2, cmds2 = _if_predelta_in("'PI1' '≤' '1,5 mbar' '300 ms' EVERY '100 ms'")
    assert doc2.errors == []
    assert cmds2[0].args["operator"] == "<="
    assert cmds2[0].args["every_ms"] == 100


@pytest.mark.parametrize(
    ("rest", "message"),
    [
        ("'PI1' '<' '1.0 mbar'", "IF_PREDELTA_IN wymaga"),
        ("'PI1' '=' '1.0 mbar' '10 s'", "IF_PREDELTA_IN wymaga operatora"),
        ("'PI1' '<' '0 mbar' '10 s'", "dodatniego progu"),
        ("'PI1' '<' '1 mbar' '1 s' EVERY '2 s'", "IF_PREDELTA_IN: EVERY nie może"),
    ],
)
def test_if_predelta_in_rejects_malformed_lines(rest: str, message: str) -> None:
    doc, _ = _if_predelta_in(rest)
    assert any(message in error for error in doc.errors), doc.errors


def test_if_predelta_in_is_forbidden_in_v6_task() -> None:
    doc = parse_oql("VERSION: 6\nTASK:\n  NAME 'a'\n  IF_PREDELTA_IN 'PI1' '<' '1.0 mbar' '10.0 s'\n")
    assert any("użyj TEST_STEP" in error for error in doc.errors), doc.errors


def test_if_predelta_in_lowers_to_dedicated_action_and_dry_run_passes() -> None:
    interp = OqlInterpreter(mode="dry-run", quiet=True)
    result = interp.run(SCENARIO)
    assert result.ok is True, interp.errors
    assert interp.vars.get("PI1") is True


def _run_predelta_in(
    interp: _FakeInterp,
    monkeypatch,
    operator: str = "<",
    threshold: float = 1.0,
    window_ms: int = 10000,
    every_ms: int = 500,
) -> StepStatus:
    clock = {"t": 0.0}
    monkeypatch.setattr(_interpreter_actions.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(_interpreter_actions, "_wait_until_sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    act = OqlAction(
        kind="if_predelta_in",
        target="PI1",
        args=f"{operator}|{threshold}|{window_ms}|{every_ms}|mbar",
        raw="IF_PREDELTA_IN ...",
    )
    return _interpreter_actions.ACTION_HANDLERS["if_predelta_in"](interp, act)


def test_if_predelta_in_fails_early_when_linear_trend_breaches_before_window_end(monkeypatch) -> None:
    # -0.2 mbar per 0.5 s → 4 mbar over 10 s, far above the 1 mbar limit, but
    # the real |Δ| is still only 0.4 mbar after two follow-up samples.
    interp = _FakeInterp([-10.0, -10.2, -10.4, -10.6, -10.8, -11.0, -11.2])
    assert _run_predelta_in(interp, monkeypatch) == StepStatus.FAILED
    assert interp.refreshes == 3  # initial + 2 follow-ups, no waiting for the breach
    assert interp._oql_delta_results["PI1"] is False
    assert interp.vars.get("PI1") is False
    assert any("prognoza liniowa" in err for err in interp.errors), interp.errors


def test_if_predelta_in_never_decides_on_a_single_followup(monkeypatch) -> None:
    # A single noisy sample would forecast a breach; the second one corrects it.
    interp = _FakeInterp([-10.0, -10.3, -10.0] + [-10.02] * 30)
    assert _run_predelta_in(interp, monkeypatch) == StepStatus.PASSED
    assert interp._oql_delta_results["PI1"] is True
    assert interp.errors == []


def test_if_predelta_in_passes_full_window_for_slow_drift(monkeypatch) -> None:
    # 0.02 mbar per 0.5 s → 0.4 mbar over 10 s < 1 mbar.
    readings = [-10.0 + 0.02 * i for i in range(21)]
    interp = _FakeInterp(readings)
    assert _run_predelta_in(interp, monkeypatch) == StepStatus.PASSED
    assert interp.refreshes == 21
    assert interp._oql_delta_results["PI1"] is True


def test_if_predelta_in_still_fails_on_real_breach(monkeypatch) -> None:
    interp = _FakeInterp([-10.0, -8.5])
    assert _run_predelta_in(interp, monkeypatch) == StepStatus.FAILED
    assert interp.refreshes == 2
    assert not any("prognoza" in err for err in interp.errors)


def test_if_predelta_in_gt_fails_early_when_trend_cannot_reach_threshold(monkeypatch) -> None:
    # 0.01 mbar per 0.5 s → 0.2 mbar over 10 s, never reaching > 1 mbar.
    readings = [-10.0 + 0.01 * i for i in range(21)]
    interp = _FakeInterp(readings)
    assert _run_predelta_in(interp, monkeypatch, operator=">") == StepStatus.FAILED
    assert interp.refreshes == 3
    assert any("prognoza liniowa" in err for err in interp.errors)

    interp_pass = _FakeInterp([-10.0, -9.9, -9.8, -9.6, -9.3, -8.9])
    assert _run_predelta_in(interp_pass, monkeypatch, operator=">") == StepStatus.PASSED
    assert interp_pass._oql_delta_results["PI1"] is True


def test_if_predelta_in_stale_refresh_never_fabricates_pass(monkeypatch) -> None:
    interp = _FakeInterp([-10.0] + [None] * 25, refresh_errors=[None] + ["adc offline"] * 25)
    assert _run_predelta_in(interp, monkeypatch) == StepStatus.FAILED
    assert any("firmware read failed: adc offline" in err for err in interp.errors)


def test_if_delta_in_behaviour_is_unchanged_by_forecast(monkeypatch) -> None:
    # Same fast trend as the predictive failure above: plain IF_DELTA_IN waits for the breach.
    interp = _FakeInterp([-10.0, -10.2, -10.4, -10.6, -10.8, -11.0, -11.2])
    clock = {"t": 0.0}
    monkeypatch.setattr(_interpreter_actions.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(_interpreter_actions, "_wait_until_sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    act = OqlAction(kind="if_delta_in", target="PI1", args="<|1.0|10000|500|mbar", raw="IF_DELTA_IN ...")
    assert _interpreter_actions.ACTION_HANDLERS["if_delta_in"](interp, act) == StepStatus.FAILED
    assert interp.refreshes == 6
    assert not any("prognoza" in err for err in interp.errors)
