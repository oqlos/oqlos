"""CALIBRATE_PRESSURE and PRESSURE: parser, physics calibration, closed-loop control."""

from __future__ import annotations

import math
import pytest

from oqlos.core import _interpreter_actions
from oqlos.core.base import StepStatus
from oqlos.core.interpreter import OqlInterpreter
from oqlos.core.oql_parser import parse_oql
from oqlos.core.pressure_control import (
    PressureCalibration,
    calibrate_pressure_channel,
    control_pressure_to_target,
)

SCENARIO = """VERSION: 6
SCENARIO: Dräger FPS 7000 z kalibracją ciśnienia
TASK:
  NAME 'Kalibracja pneumatyczna maski'
  SET 'zawór 2' '1'
  SET 'PUMP' '50%'
  TIMER '7.0 s'
  SET 'PUMP' 'off'
  CALIBRATE_PRESSURE 'PI1'

TEST_STEP:
  NAME 'Wytworzenie podciśnienia NC'
  PRESSURE 'PI1' '-10.0 mbar'
  RANGE 'PI1' '-11.0 mbar' .. '-9.0 mbar'
  VAL 'PI1' 'mbar'
  PASS 'PI1' 'OK'
  FAIL 'PI1' 'NOK'
"""


def _parse_single_task(line: str):
    return parse_oql(f"VERSION: 6\nTASK:\n  NAME 'cal'\n  {line}\n")


def test_calibrate_and_pressure_parse_valid_forms() -> None:
    doc = parse_oql(SCENARIO)
    assert doc.errors == []
    cal_cmd = next(c for b in doc.goals() for c in b.cmds if c.cmd == "CALIBRATE_PRESSURE")
    assert cal_cmd.args == {
        "sensor": "PI1",
        "unit": "mbar",
        "limit_min": -25,
        "limit_max": 25,
        "every_ms": 200,
        "timeout_ms": 30000,
    }
    p_cmd = next(c for b in doc.goals() for c in b.cmds if c.cmd == "PRESSURE")
    assert p_cmd.args == {
        "sensor": "PI1",
        "target": -10,
        "tolerance": 0.3,
        "unit": "mbar",
        "limit_min": -25,
        "limit_max": 25,
        "every_ms": 200,
        "timeout_ms": 20000,
    }

    compact = _parse_single_task(
        "PRESSURE 'PI1' '-10,25mbar' TOLERANCE '0.1 mbar' EVERY '100 ms' TIMEOUT '15 s' LIMIT '-20 mbar' .. '15 mbar'"
    )
    assert compact.errors == []
    cmd = compact.goals()[0].cmds[0]
    assert cmd.args == {
        "sensor": "PI1",
        "target": -10.25,
        "tolerance": 0.1,
        "unit": "mbar",
        "limit_min": -20,
        "limit_max": 15,
        "every_ms": 100,
        "timeout_ms": 15000,
    }

    split_tokens = _parse_single_task("PRESSURE PI1 -10 mbar")
    assert split_tokens.errors == []
    assert split_tokens.goals()[0].cmds[0].args["target"] == -10
    assert split_tokens.goals()[0].cmds[0].args["unit"] == "mbar"


@pytest.mark.parametrize(
    ("line", "fragment"),
    [
        ("PRESSURE 'PI1'", "PRESSURE wymaga"),
        ("PRESSURE '' '-10 mbar'", "niepustej nazwy"),
        ("PRESSURE 'PI1' '10 V'", "nieobsługiwana jednostka"),
        ("PRESSURE 'PI1' '-10 mbar' TOLERANCE '0 mbar'", "dodatnia"),
        ("PRESSURE 'PI1' '-30 mbar' LIMIT '-25 mbar' .. '25 mbar'", "wykracza poza LIMIT"),
        ("PRESSURE 'PI1' '-10 mbar' EVERY '5 s' TIMEOUT '2 s'", "EVERY nie może"),
        ("PRESSURE 'PI1' '-10 mbar' TIMEOUT '1 s' TIMEOUT '2 s'", "zduplikowana klauzula"),
        ("CALIBRATE_PRESSURE 'PI1' LIMIT '10 mbar' .. '-10 mbar'", "min musi być mniejszy"),
        ("CALIBRATE_PRESSURE 'PI1' EVERY '0 s'", "dodatniego czasu"),
    ],
)
def test_pressure_rejects_malformed_lines(line: str, fragment: str) -> None:
    doc = _parse_single_task(line)
    assert any(fragment in err for err in doc.errors), doc.errors


class _PneumaticPlant:
    """Deterministic mask + LP pneumatic simulator with strict safety invariants."""

    def __init__(
        self,
        *,
        initial: float = 0.0,
        ambient: float = 0.0,
        pos_gain: float = 0.12,
        vac_gain: float = 0.14,
        bleed_decay: float = 1.4,
        coast_rate: float = 0.0,
        dead_mode: str | None = None,
    ) -> None:
        self.t = 0.0
        self.p = float(initial)
        self.ambient = float(ambient)
        self.pos_gain = pos_gain
        self.vac_gain = vac_gain
        self.bleed_decay = bleed_decay
        self.coast_rate = coast_rate
        self.dead_mode = dead_mode
        self.pump = 0.0
        self.valves: dict[str, bool] = {"valve-2": True, "valve-4": False, "valve-5": False, "valve-6": False}
        self.history: list[tuple[str, str, object]] = []
        self.after_advance_hook = None

    def _assert_mutex(self) -> None:
        active_lp = [v for v in ("valve-4", "valve-5", "valve-6") if self.valves[v]]
        assert len(active_lp) <= 1, f"Multiple LP valves active simultaneously: {active_lp}"
        if self.pump > 0 and not (self.valves["valve-2"] and not active_lp):
            assert active_lp in (["valve-5"], ["valve-6"]), f"Pump active without pump valve: {active_lp}"

    def _advance(self, dt: float) -> None:
        if dt <= 0:
            return
        self.t += dt
        if self.valves["valve-5"] and self.pump > 0 and self.dead_mode != "pressurize":
            self.p += self.pos_gain * self.pump * dt
        elif self.valves["valve-6"] and self.pump > 0 and self.dead_mode != "vacuum":
            self.p -= self.vac_gain * self.pump * dt
        elif self.valves["valve-4"] and self.dead_mode != "bleed":
            self.p = self.ambient + (self.p - self.ambient) * math.exp(-self.bleed_decay * dt)
        elif self.coast_rate:
            self.p += self.coast_rate * dt
        if self.after_advance_hook:
            self.after_advance_hook(self)

    def now(self) -> float:
        return self.t

    def sleep(self, secs: float) -> None:
        self._advance(max(0.0, secs))

    def read(self) -> float:
        return self.p

    def set_pump(self, power_pct: float) -> None:
        self.pump = float(power_pct)
        self.history.append(("pump", "PUMP", self.pump))
        self._assert_mutex()

    def set_valve(self, valve_id: str, state: bool) -> None:
        assert valve_id in ("valve-4", "valve-5", "valve-6"), f"Unexpected non-LP valve touched: {valve_id}"
        self.valves[valve_id] = bool(state)
        self.history.append(("valve", valve_id, bool(state)))
        self._assert_mutex()


def test_calibrate_pressure_identifies_mask_and_leaves_safe_state() -> None:
    plant = _PneumaticPlant(pos_gain=0.11, vac_gain=0.13, bleed_decay=1.5)
    cal = calibrate_pressure_channel(
        sensor="PI1",
        unit="mbar",
        limit_min=-25.0,
        limit_max=25.0,
        every_s=0.1,
        timeout_s=20.0,
        read=plant.read,
        sleep=plant.sleep,
        set_pump=plant.set_pump,
        set_valve=plant.set_valve,
        now=plant.now,
    )
    assert cal.calibrated is True
    assert 0.08 < cal.vacuum_gain_per_pct < 0.2
    assert 0.07 < cal.pressurize_gain_per_pct < 0.2
    assert cal.bleed_decay_rate > 0.5
    assert plant.pump == 0.0
    assert plant.valves == {"valve-2": True, "valve-4": False, "valve-5": False, "valve-6": False}
    assert abs(plant.p) <= 0.5


def test_calibrate_pressure_fails_when_mask_has_no_pressure_response() -> None:
    plant = _PneumaticPlant(dead_mode="vacuum")
    with pytest.raises(RuntimeError, match="brak odpowiedzi toru 'vacuum'"):
        calibrate_pressure_channel(
            sensor="PI1",
            unit="mbar",
            limit_min=-25.0,
            limit_max=25.0,
            every_s=0.1,
            timeout_s=10.0,
            read=plant.read,
            sleep=plant.sleep,
            set_pump=plant.set_pump,
            set_valve=plant.set_valve,
            now=plant.now,
        )
    assert plant.pump == 0.0
    assert not any(plant.valves[v] for v in ("valve-4", "valve-5", "valve-6"))


def test_calibrate_pressure_excludes_actuator_engage_latency_from_pulse_window() -> None:
    """Slow HTTP/Modbus engage calls must not consume the 2s calibration drive window."""
    plant = _PneumaticPlant(pos_gain=0.11, vac_gain=0.13, bleed_decay=1.5)

    def delayed_set_valve(valve_id: str, state: bool) -> None:
        if state:
            plant.t += 1.05
        plant.set_valve(valve_id, state)

    def delayed_set_pump(power_pct: float) -> None:
        if power_pct > 0:
            plant.t += 1.05
        plant.set_pump(power_pct)

    cal = calibrate_pressure_channel(
        sensor="PI1",
        unit="mbar",
        limit_min=-25.0,
        limit_max=25.0,
        every_s=0.1,
        timeout_s=20.0,
        read=plant.read,
        sleep=plant.sleep,
        set_pump=delayed_set_pump,
        set_valve=delayed_set_valve,
        now=plant.now,
    )
    assert cal.calibrated is True
    assert 0.08 < cal.vacuum_gain_per_pct < 0.2
    assert 0.07 < cal.pressurize_gain_per_pct < 0.2
    assert cal.bleed_decay_rate > 0.5
    assert plant.pump == 0.0
    assert not any(plant.valves[v] for v in ("valve-4", "valve-5", "valve-6"))


@pytest.mark.parametrize(
    ("initial", "target", "tolerance"),
    [
        (0.0, -10.0, 0.3),
        (-2.0, -10.25, 0.1),
        (0.0, 3.0, 0.3),
        (-15.0, -10.0, 0.3),
        (-8.0, 0.0, 0.3),
    ],
)
def test_control_pressure_converges_for_vacuum_overpressure_overshoot_and_bleed(
    initial: float, target: float, tolerance: float
) -> None:
    plant = _PneumaticPlant(initial=initial, pos_gain=0.11, vac_gain=0.13, bleed_decay=1.5)
    cal = PressureCalibration(
        unit="mbar",
        ambient=0.0,
        pressurize_gain_per_pct=0.11,
        vacuum_gain_per_pct=0.13,
        bleed_decay_rate=1.5,
        calibrated=True,
    )
    res = control_pressure_to_target(
        sensor="PI1",
        target=target,
        tolerance=tolerance,
        unit="mbar",
        limit_min=-25.0,
        limit_max=25.0,
        every_s=0.1,
        timeout_s=20.0,
        calibration=cal,
        read=plant.read,
        sleep=plant.sleep,
        set_pump=plant.set_pump,
        set_valve=plant.set_valve,
        now=plant.now,
    )
    assert abs(float(res["value"]) - target) <= tolerance
    assert plant.pump == 0.0
    assert plant.valves == {"valve-2": True, "valve-4": False, "valve-5": False, "valve-6": False}
    if initial < target <= 0.0 or target == 0.0:
        assert any(v == "valve-4" and s for kind, v, s in plant.history if kind == "valve")


def test_control_pressure_aborts_on_safety_limit_and_timeout_and_missing_read() -> None:
    # Over-limit pressure aborts immediately and shuts down actuators
    over = _PneumaticPlant(initial=26.0)
    with pytest.raises(RuntimeError, match="przekroczony limit bezpieczeństwa"):
        control_pressure_to_target(
            sensor="PI1", target=3.0, tolerance=0.3, unit="mbar",
            limit_min=-25.0, limit_max=25.0, every_s=0.1, timeout_s=5.0,
            calibration=None, read=over.read, sleep=over.sleep,
            set_pump=over.set_pump, set_valve=over.set_valve, now=over.now,
        )
    assert over.pump == 0.0

    # Missing read throws immediately
    with pytest.raises(RuntimeError, match="brak ważnego odczytu"):
        control_pressure_to_target(
            sensor="PI1", target=-10.0, tolerance=0.3, unit="mbar",
            limit_min=-25.0, limit_max=25.0, every_s=0.1, timeout_s=5.0,
            calibration=None, read=lambda: None, sleep=lambda _: None,
            set_pump=over.set_pump, set_valve=over.set_valve, now=over.now,
        )

    # Dead pump times out cleanly
    dead = _PneumaticPlant(initial=0.0, dead_mode="vacuum")
    with pytest.raises(RuntimeError, match="PRESSURE timeout"):
        control_pressure_to_target(
            sensor="PI1", target=-10.0, tolerance=0.3, unit="mbar",
            limit_min=-25.0, limit_max=25.0, every_s=0.1, timeout_s=1.0,
            calibration=None, read=dead.read, sleep=dead.sleep,
            set_pump=dead.set_pump, set_valve=dead.set_valve, now=dead.now,
        )
    assert dead.pump == 0.0
    assert not any(dead.valves[v] for v in ("valve-4", "valve-5", "valve-6"))


def test_interpreter_dry_run_and_execute_pressure_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    dry = OqlInterpreter(mode="dry-run", quiet=True)
    dry_res = dry.run(SCENARIO)
    assert dry_res.ok is True, dry.errors
    assert dry.sensor_values["PI1"] == -10.0

    plant = _PneumaticPlant(pos_gain=0.12, vac_gain=0.14, bleed_decay=1.5)

    class _FakeFw:
        last_read_failures: dict = {}

        def read_all_sensors(self):
            return {"PI1": plant.p}

        def set_peripheral(self, target: str, value):
            norm = target.strip().lower()
            if norm in ("pump", "pompa"):
                plant.set_pump(float(value))
            elif norm.startswith("valve-") or norm.startswith("zaw"):
                v_id = norm.replace("zawór ", "valve-").replace("zawor ", "valve-")
                if v_id == "valve-2":
                    plant.valves["valve-2"] = bool(value)
                else:
                    plant.set_valve(v_id, bool(value))
            return {"ok": True}

    monkeypatch.setattr(_interpreter_actions, "_wait_until_sleep", lambda s: plant.sleep(s))
    monkeypatch.setattr(_interpreter_actions.time, "monotonic", plant.now)
    import oqlos.core.pressure_control as pc
    monkeypatch.setattr(pc.time, "monotonic", plant.now)

    interp = OqlInterpreter(mode="execute", quiet=True, use_plugin_gateway=False)
    interp._fw_exec._firmware = _FakeFw()
    interp._fw_exec.resolve_peripheral_id = lambda t: (  # type: ignore[method-assign]
        "pump-main" if "pump" in t.lower() else ("valve" if "valve" in t.lower() or "zaw" in t.lower() else None)
    )
    interp._skip_waits = False
    # Fast-forward initial TIMER '7.0 s'
    monkeypatch.setattr(_interpreter_actions, "_do_sleep", lambda *_: None)

    exec_res = interp.run(SCENARIO)
    assert exec_res.ok is True, (interp.errors, exec_res.steps)
    assert "PI1" in interp._pressure_calibrations
    assert -11.0 <= interp.sensor_values["PI1"] <= -9.0


def test_pressure_control_and_calibration_invoke_simultaneous_valve_and_pump() -> None:
    plant = _PneumaticPlant()
    simultaneous: list[tuple[str, bool, float]] = []

    def set_valve_and_pump(valve_id: str, on: bool, power_pct: float) -> None:
        simultaneous.append((valve_id, on, power_pct))
        plant.set_valve(valve_id, on)
        plant.set_pump(power_pct)

    cal = calibrate_pressure_channel(
        sensor="PI1",
        unit="mbar",
        limit_min=-25.0,
        limit_max=25.0,
        every_s=0.1,
        timeout_s=20.0,
        read=plant.read,
        sleep=plant.sleep,
        set_pump=plant.set_pump,
        set_valve=plant.set_valve,
        now=plant.now,
        set_valve_and_pump=set_valve_and_pump,
    )
    assert ("valve-6", True, 50.0) in simultaneous
    assert ("valve-6", False, 0.0) in simultaneous
    assert ("valve-5", True, 50.0) in simultaneous
    assert ("valve-5", False, 0.0) in simultaneous

    simultaneous.clear()
    plant.p = 0.0
    res = control_pressure_to_target(
        sensor="PI1",
        target=-8.0,
        tolerance=0.4,
        unit="mbar",
        limit_min=-25.0,
        limit_max=25.0,
        every_s=0.1,
        timeout_s=20.0,
        calibration=cal,
        read=plant.read,
        sleep=plant.sleep,
        set_pump=plant.set_pump,
        set_valve=plant.set_valve,
        now=plant.now,
        set_valve_and_pump=set_valve_and_pump,
    )
    assert abs(float(res["value"]) - (-8.0)) <= 0.4
    assert any(v == "valve-6" and on is True and p > 0 for v, on, p in simultaneous)
    assert any(v == "valve-6" and on is False and p == 0.0 for v, on, p in simultaneous)
