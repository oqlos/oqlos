"""
Action handlers for the OQL interpreter.

Extracted from interpreter.py to reduce god module complexity.
Each handler is a focused function with CC<10.
"""

from __future__ import annotations

import re
import time
from typing import Any, TYPE_CHECKING

from oqlos.core._action_motor2 import (
    _post_motor2_move_relative,
    _post_motor2_reciprocate,
    _post_motor2_stop,
    _try_exec_motor2_set,
)
from oqlos.models.dsl_models import OqlAction, OqlCondition

if TYPE_CHECKING:
    from oqlos.core.interpreter import OqlInterpreter
    from oqlos.core.base import StepStatus


_ACTION_TOKEN_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|(\S+)')


def _extract_action_tokens(text: str) -> list[str]:
    """Split an action line into quoted and bare tokens."""
    tokens: list[str] = []
    for match in _ACTION_TOKEN_RE.finditer(text or ""):
        tokens.append(next(group for group in match.groups() if group is not None))
    return tokens


def _drop_command_token(act: OqlAction) -> list[str]:
    """Return action tokens without the leading command name."""
    tokens = _extract_action_tokens(act.args or act.raw)
    command = str(act.method or "").strip().upper()
    if command and tokens and tokens[0].upper() == command:
        return tokens[1:]
    return tokens


def _coerce_expected_value(value: Any) -> Any:
    """Convert string tokens into comparable scalar values when possible."""
    if isinstance(value, (bool, int, float)) or value is None:
        return value

    text = str(value).strip()
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False

    try:
        numeric = float(text.replace(",", "."))
    except ValueError:
        return text
    return int(numeric) if numeric.is_integer() else numeric


def _compare_values(actual: Any, operator: str, expected: Any) -> bool:
    """Compare actual vs expected using a lightweight assertion operator."""
    op = (operator or "==").strip().lower()
    left = _coerce_expected_value(actual)
    right = _coerce_expected_value(expected)

    if op in {"=", "=="}:
        return left == right
    if op == "!=":
        return left != right
    if op == "contains":
        return str(right) in str(left)

    try:
        left_num = float(left)
        right_num = float(right)
    except (TypeError, ValueError):
        return False

    if op == ">":
        return left_num > right_num
    if op == ">=":
        return left_num >= right_num
    if op == "<":
        return left_num < right_num
    if op == "<=":
        return left_num <= right_num
    return False


def _oql_quote(value: Any) -> str:
    text = str(value or "")
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _format_set_command(target: Any, value: Any) -> str:
    return f"SET {_oql_quote(target)} {_oql_quote(value)}"


def _get_nested_value(payload: Any, path: str) -> Any:
    """Resolve a dotted JSON-like path from a nested structure."""
    current = payload
    for part in str(path or "").split("."):
        if part == "":
            continue
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
            continue
        if isinstance(current, list) and part.isdigit():
            idx = int(part)
            if idx >= len(current):
                return None
            current = current[idx]
            continue
        return None
    return current


def _record_failure(interp: "OqlInterpreter", key: str, message: str) -> "StepStatus":
    """Record a failing diagnostic/assertion in interpreter state."""
    interp.vars.set(f"failure:{key}", True)
    interp.errors.append(message)
    interp.out.error(message)
    from oqlos.core.base import StepStatus
    return StepStatus.FAILED


def _mark_success(interp: "OqlInterpreter", key: str) -> None:
    """Mark a diagnostic target as passing."""
    interp.vars.set(f"failure:{key}", False)


def _normalize_bool(value: Any) -> bool | None:
    """Normalize a valve-style state token into a boolean."""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in {"1", "true", "on", "open", "opened", "yes"}:
        return True
    if text in {"0", "false", "off", "closed", "close", "no"}:
        return False
    return None


def _lookup_peripheral_state(interp: "OqlInterpreter", target: str) -> Any:
    """Resolve a peripheral or valve state from stored variables."""
    direct = interp.vars.get(target)
    if direct is not None:
        return direct

    for key, value in interp.vars.all().items():
        try:
            if interp._resolve_peripheral_id(str(key)) == target:
                return value
        except Exception:
            continue
    return None


def _mock_api_response(interp: "OqlInterpreter", endpoint: str) -> dict[str, Any]:
    """Return deterministic API payloads for dry-run diagnostics."""
    normalized = str(endpoint or "").strip()
    if normalized == "/api/v1/hardware/health":
        return {
            "mode": "real",
            "modbus-adc": "ok",
            "motor": "ok",
            "modbus": "ttyACM0",
        }
    if normalized == "/api/v1/hardware/identify":
        return {
            "adapters": {
                "motor-dri0050": {"status": "ok"},
                "motor-tic249": {"status": "ok"},
                "modbus-io": {"status": "ok"},
                "modbus-adc": {"status": "ok"},
            }
        }
    if normalized == "/api/v1/peripherals":
        return {"peripherals": interp.vars.all()}
    if normalized == "/api/v1/state":
        return {
            "variables": interp.vars.all(),
            "sensors": dict(interp.sensor_values),
        }
    return {"ok": True, "path": normalized}


def exec_action_task(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute TASK action."""
    args_interpolated = interp.vars.interpolate(act.args)
    interp.out.step("    🔨", args_interpolated)
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def exec_action_save(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute SAVE action."""
    val = interp.vars.get(act.target)
    if val is None:
        val = interp.sensor_values.get(act.target)
    if val is None:
        val = interp.sensor_values.get(act.target, 0.0) if act.target.startswith("AI") else "OK"
    interp.vars.set(act.target, val)
    interp.out.step("    💾", f"SAVE {act.target} = {val}")
    from oqlos.core.base import StepStatus

    # SAVE utrwala pomiar — zadeklarowane progi oceniamy w momencie zapisu,
    # tak jak przy VAL/GET.
    numeric = interp._coerce_float(val)
    if numeric is not None:
        return _evaluate_val_thresholds(interp, act.target, float(numeric), "")
    return StepStatus.PASSED


def parse_wait_secs(raw: str) -> float:
    """Parse a WAIT value to seconds. Default unit is ms."""
    low = raw.lower().strip()
    match = re.search(r"[-+]?\d*\.?\d+", low.replace(",", "."))
    if not match:
        return 0.0
    num = float(match.group(0))
    if "s" in low and "ms" not in low:
        return num  # explicit seconds
    # bare number or explicit "ms" → milliseconds
    return num / 1000.0


def exec_action_wait(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute WAIT action."""
    secs = parse_wait_secs(act.args)
    if interp.mode == "dry-run":
        interp.out.step("    ⏳", f"WAIT {secs}s (simulated)")
    elif interp._skip_waits:
        interp.out.step("    ⏳", f"WAIT {secs}s (skipped)")
    else:
        _do_sleep(interp, secs, f"WAIT {secs}s")
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def _wait_until_sleep(secs: float) -> None:
    time.sleep(max(secs, 0.0))


def _delta_satisfies(abs_delta: float, operator: str, threshold: float) -> bool:
    if operator == "<":
        return abs_delta < threshold
    if operator == "<=":
        return abs_delta <= threshold
    if operator == ">":
        return abs_delta > threshold
    if operator == ">=":
        return abs_delta >= threshold
    raise ValueError(f"Unsupported IF_DELTA_IN operator: {operator!r}")


def _read_fresh_sensor(interp: "OqlInterpreter", sensor: str, label: str) -> tuple[float | None, float | None, Any]:
    try:
        interp._refresh_sensors_from_firmware()
    except Exception as exc:  # noqa: BLE001 - reported by caller
        interp.out.warn(f"Could not refresh sensors during {label}: {exc}")
    refresh_error = getattr(interp, "sensor_refresh_error", None)
    reported = interp._coerce_float(interp.sensor_values.get(sensor))
    value = None if refresh_error else reported
    return value, reported, refresh_error


_PREDELTA_MIN_FOLLOWUPS = 2


def _linear_forecast_abs_delta(samples: list[tuple[float, float]], horizon_s: float) -> float | None:
    """Least-squares line through ``(t, Δ)`` samples, evaluated at ``horizon_s``.

    ``samples`` always start with ``(0.0, 0.0)``. Returns ``None`` when the time
    axis is degenerate (all samples at the same instant).
    """
    n = len(samples)
    mean_t = sum(t for t, _ in samples) / n
    mean_d = sum(d for _, d in samples) / n
    var_t = sum((t - mean_t) ** 2 for t, _ in samples)
    if var_t <= 0:
        return None
    slope = sum((t - mean_t) * (d - mean_d) for t, d in samples) / var_t
    intercept = mean_d - slope * mean_t
    return abs(slope * horizon_s + intercept)


def _run_delta_window(interp: "OqlInterpreter", act: OqlAction, name: str, predictive: bool) -> "StepStatus":
    from oqlos.core.base import StepStatus

    sensor = str(act.target or "").strip()
    op, thr_raw, win_raw, every_raw, unit = (str(act.args or "").split("|") + [""] * 5)[:5]
    threshold = float(thr_raw)
    window_s = int(win_raw) / 1000.0
    every_s = min(int(every_raw) / 1000.0, window_s)
    label = f"{name} [{sensor}] |Δ| {op} {threshold:g} {unit} / {window_s:g}s".strip()

    delta_results = getattr(interp, "_oql_delta_results", None)
    if delta_results is None:
        delta_results = {}
        setattr(interp, "_oql_delta_results", delta_results)

    def finish(ok: bool, message: str) -> "StepStatus":
        delta_results[sensor] = ok
        interp.vars.set(sensor, ok)
        if ok:
            interp.out.step("    ✅", message)
            return StepStatus.PASSED
        interp.errors.append(message)
        interp.out.error(message)
        return StepStatus.FAILED

    if interp.mode != "execute" or interp._skip_waits:
        delta_results[sensor] = True
        interp.vars.set(sensor, True)
        interp.out.step("    ⏳", f"{label} → true (simulated)")
        return StepStatus.PASSED

    started = time.monotonic()
    initial, reported, refresh_error = _read_fresh_sensor(interp, sensor, label)
    if initial is None:
        message = f"{name} {sensor}: brak początkowego odczytu liczbowego ({reported})"
        if refresh_error:
            message += f" (firmware read failed: {refresh_error})"
        return finish(False, message)

    valid_followups = 0
    max_abs_delta = 0.0
    is_upper_bound = op in {"<", "<="}
    samples: list[tuple[float, float]] = [(0.0, 0.0)]

    while True:
        elapsed = time.monotonic() - started
        remaining = window_s - elapsed
        if remaining <= 0:
            break
        _wait_until_sleep(min(every_s, remaining))
        value, reported, refresh_error = _read_fresh_sensor(interp, sensor, label)
        elapsed = time.monotonic() - started
        if value is None:
            continue
        valid_followups += 1
        delta = round(value - initial, 9)
        abs_delta = abs(delta)
        if abs_delta > max_abs_delta:
            max_abs_delta = abs_delta
        samples.append((elapsed, delta))

        if is_upper_bound and not _delta_satisfies(abs_delta, op, threshold):
            return finish(False, (
                f"{name} {sensor} failed after {elapsed:.2f}s: "
                f"{initial:g} → {value:g} {unit} (|Δ|={abs_delta:g}, expected {op} {threshold:g})"
            ).strip())

        if not is_upper_bound and _delta_satisfies(abs_delta, op, threshold):
            return finish(True, f"{label}: {initial:g} → {value:g} (|Δ|={abs_delta:g}) po {elapsed:.2f}s → true")

        if predictive and valid_followups >= _PREDELTA_MIN_FOLLOWUPS:
            forecast = _linear_forecast_abs_delta(samples, window_s)
            if forecast is not None and not _delta_satisfies(forecast, op, threshold):
                rate = (samples[-1][1] - samples[0][1]) / elapsed if elapsed > 0 else 0.0
                return finish(False, (
                    f"{name} {sensor} failed after {elapsed:.2f}s (prognoza liniowa): "
                    f"|Δ|={abs_delta:g}, trend {rate:+.4g} {unit}/s → prognoza |Δ|={forecast:g} "
                    f"po {window_s:g}s nie spełnia {op} {threshold:g} {unit}"
                ).strip())

    if valid_followups == 0:
        message = f"{name} {sensor}: brak ważnego odczytu w oknie {int(win_raw)} ms"
        if refresh_error:
            message += f" (firmware read failed: {refresh_error})"
        return finish(False, message)

    if is_upper_bound:
        return finish(True, f"{label}: max |Δ|={max_abs_delta:g} ({valid_followups} odczyt.) → true")

    return finish(False, (
        f"{name} {sensor} failed after {int(win_raw)} ms: "
        f"max |Δ|={max_abs_delta:g} did not satisfy {op} {threshold:g} {unit}"
    ).strip())


def exec_action_if_delta_in(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """IF_DELTA_IN: observe ``|p(t) - p0|`` over ``window_ms`` with early exit.

    - ``<`` / ``<=`` fail immediately when ``|p(t) - p0|`` breaches the limit.
    - ``>`` / ``>=`` pass immediately when ``|p(t) - p0|`` meets the limit.
    Stores the boolean result per sensor for a following ``VAL '<sensor>' 'bool'``.
    """
    return _run_delta_window(interp, act, "IF_DELTA_IN", predictive=False)


def exec_action_if_predelta_in(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """IF_PREDELTA_IN: ``IF_DELTA_IN`` plus a linear forecast of ``|Δ|`` at window end.

    After at least two valid follow-up readings a least-squares line through
    ``(t, Δ)`` is extrapolated to the end of the window. When that forecast does
    not satisfy the criterion the step ends ``False`` immediately, without
    waiting for the real breach or for the window to elapse.
    """
    return _run_delta_window(interp, act, "IF_PREDELTA_IN", predictive=True)


def exec_action_wait_until(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """WAIT_UNTIL: poll the sensor until it is in range; TIMEOUT fails like ERROR.

    A precondition, not a verdict. Every poll refreshes firmware sensors so a
    stale cached reading can never satisfy the wait.
    """
    from oqlos.core.base import StepStatus

    sensor = str(act.target or "").strip()
    lo_raw, hi_raw, every_raw, timeout_raw, unit = (str(act.args or "").split("|") + [""] * 5)[:5]
    lo, hi = float(lo_raw), float(hi_raw)
    every_s, timeout_s = int(every_raw) / 1000.0, int(timeout_raw) / 1000.0
    label = f"WAIT_UNTIL [{sensor}] {lo:g}..{hi:g} {unit}".strip()
    if interp.mode != "execute" or interp._skip_waits:
        interp.out.step("    ⏳", f"{label} (simulated)")
        return StepStatus.PASSED

    started = time.monotonic()
    value: float | None = None
    while True:
        try:
            interp._refresh_sensors_from_firmware()
        except Exception as exc:  # noqa: BLE001 - reported and retried until TIMEOUT
            interp.out.warn(f"Could not refresh sensors during {label}: {exc}")
        refresh_error = getattr(interp, "sensor_refresh_error", None)
        reported = interp._coerce_float(interp.sensor_values.get(sensor))
        # A failed read leaves the previous value in the cache. It must never
        # satisfy the wait: that is what made the rig report an identical
        # pressure on every run while the analog input actually moved.
        value = None if refresh_error else reported
        elapsed = time.monotonic() - started
        if value is not None and lo <= value <= hi:
            interp.vars.set(sensor, value)
            interp.out.step("    ⏳", f"{label}: {sensor}={value:g} po {elapsed:.1f} s")
            return StepStatus.PASSED
        remaining = timeout_s - elapsed
        if remaining <= 0:
            message = (
                f"WAIT_UNTIL timeout after {int(timeout_raw)} ms: "
                f"{sensor}={value if value is not None else reported} "
                f"not in {lo:g}..{hi:g} {unit}".strip()
            )
            if refresh_error:
                message += f" (firmware read failed: {refresh_error})"
            interp.errors.append(message)
            interp.out.error(message)
            return StepStatus.FAILED
        _wait_until_sleep(min(every_s, remaining))


def _set_lp_pump(interp: "OqlInterpreter", power_pct: float) -> None:
    val = "0" if power_pct <= 0 else f"{int(round(power_pct))}%"
    res = interp._exec_set_peripheral(OqlAction(kind="set", target="PUMP", args=val), val)
    if res is not None:
        raise RuntimeError(f"PUMP command failed ({val})")
    interp.vars.set("PUMP", val)


def _set_lp_valve(interp: "OqlInterpreter", valve_id: str, state: bool) -> None:
    val = "1" if state else "0"
    res = interp._exec_set_peripheral(OqlAction(kind="set", target=valve_id, args=val), val)
    if res is not None:
        raise RuntimeError(f"Valve command failed ({valve_id}={val})")
    interp.vars.set(valve_id, state)


def _read_pressure_value(interp: "OqlInterpreter", sensor: str, label: str) -> float | None:
    val, _, refresh_error = _read_fresh_sensor(interp, sensor, label)
    if refresh_error:
        raise RuntimeError(f"{label} sensor read failed: {refresh_error}")
    return val


def _pressure_max_power_pct(interp: "OqlInterpreter") -> float:
    raw = interp.vars.get("runtime.stacknet.pump.max_power_pct")
    if raw is None:
        return 100.0
    parsed = interp._coerce_float(raw)
    if parsed is None or parsed <= 0:
        return 100.0
    return min(100.0, float(parsed))


def exec_action_calibrate_pressure(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """CALIBRATE_PRESSURE: characterize LP pump + bleed valves with the mounted mask."""
    from oqlos.core.base import StepStatus
    from oqlos.core.pressure_control import PressureCalibration, calibrate_pressure_channel

    sensor = str(act.target or "").strip()
    unit, lmin_raw, lmax_raw, every_raw, timeout_raw = (str(act.args or "").split("|") + [""] * 5)[:5]
    unit = unit or "mbar"
    limit_min, limit_max = float(lmin_raw), float(lmax_raw)
    every_s, timeout_s = int(every_raw) / 1000.0, int(timeout_raw) / 1000.0
    label = f"CALIBRATE_PRESSURE [{sensor}] ({unit})"

    cals = getattr(interp, "_pressure_calibrations", None)
    if cals is None:
        cals = {}
        setattr(interp, "_pressure_calibrations", cals)

    if interp.mode != "execute" or interp._skip_waits:
        cal = PressureCalibration(unit=unit, calibrated=True)
        cals[sensor] = cal
        interp.vars.set(f"{sensor}.calibration", cal.to_dict())
        interp.out.step("    🧪", f"{label} → calibrated (simulated)")
        return StepStatus.PASSED

    try:
        cal = calibrate_pressure_channel(
            sensor=sensor,
            unit=unit,
            limit_min=limit_min,
            limit_max=limit_max,
            every_s=every_s,
            timeout_s=timeout_s,
            read=lambda: _read_pressure_value(interp, sensor, label),
            sleep=_wait_until_sleep,
            set_pump=lambda power: _set_lp_pump(interp, power),
            set_valve=lambda valve_id, state: _set_lp_valve(interp, valve_id, state),
            max_power_pct=_pressure_max_power_pct(interp),
        )
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        interp.errors.append(message)
        interp.out.error(message)
        return StepStatus.FAILED

    cals[sensor] = cal
    interp.vars.set(f"{sensor}.calibration", cal.to_dict())
    interp.out.step(
        "    ✅",
        f"{label}: vac={cal.vacuum_gain_per_pct:.4f}, bleed={cal.bleed_decay_rate:.3f}, "
        f"pos={cal.pressurize_gain_per_pct:.4f} {unit}/(%·s)",
    )
    return StepStatus.PASSED


def exec_action_pressure(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """PRESSURE: closed-loop adaptive regulation of LP pressure to ``target ± tolerance``."""
    from oqlos.core.base import StepStatus
    from oqlos.core.pressure_control import control_pressure_to_target

    sensor = str(act.target or "").strip()
    t_raw, tol_raw, unit, lmin_raw, lmax_raw, every_raw, timeout_raw = (
        str(act.args or "").split("|") + [""] * 7
    )[:7]
    target, tolerance = float(t_raw), float(tol_raw)
    unit = unit or "mbar"
    limit_min, limit_max = float(lmin_raw), float(lmax_raw)
    every_s, timeout_s = int(every_raw) / 1000.0, int(timeout_raw) / 1000.0
    label = f"PRESSURE [{sensor}] → {target:g} ± {tolerance:g} {unit}"

    cals = getattr(interp, "_pressure_calibrations", None)
    if cals is None:
        cals = {}
        setattr(interp, "_pressure_calibrations", cals)

    if interp.mode != "execute" or interp._skip_waits:
        interp.sensor_values[sensor] = target
        interp.vars.set(sensor, target)
        interp.out.step("    🎯", f"{label} (simulated)")
        return StepStatus.PASSED

    try:
        outcome = control_pressure_to_target(
            sensor=sensor,
            target=target,
            tolerance=tolerance,
            unit=unit,
            limit_min=limit_min,
            limit_max=limit_max,
            every_s=every_s,
            timeout_s=timeout_s,
            calibration=cals.get(sensor),
            read=lambda: _read_pressure_value(interp, sensor, label),
            sleep=_wait_until_sleep,
            set_pump=lambda power: _set_lp_pump(interp, power),
            set_valve=lambda valve_id, state: _set_lp_valve(interp, valve_id, state),
            max_power_pct=_pressure_max_power_pct(interp),
        )
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        interp.errors.append(message)
        interp.out.error(message)
        return StepStatus.FAILED

    value = float(outcome["value"])
    cals[sensor] = outcome["calibration"]
    interp.sensor_values[sensor] = value
    interp.vars.set(sensor, value)
    interp.out.step(
        "    ✅",
        f"{label}: {sensor}={value:.3g} {unit} po {outcome['elapsed_s']}s ({outcome['polls']} odczyt.)",
    )
    return StepStatus.PASSED


def _do_sleep(interp: "OqlInterpreter", secs: float, label: str) -> None:
    """Perform sleep operation."""
    import asyncio
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            interp.out.step("    ⏳", f"{label} (skipped in sync)")
        else:
            loop.run_until_complete(asyncio.sleep(max(secs, 0.0)))
            interp.out.step("    ⏳", label)
    except RuntimeError:
        time.sleep(max(secs, 0.0))
        interp.out.step("    ⏳", label)


def exec_action_min_max(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Register a MIN/MAX threshold for later VAL evaluation."""
    from oqlos.core.base import StepStatus

    sensor = str(act.target or "").strip()
    if not sensor:
        interp.out.error(f"Malformed {act.kind.upper()} without target: {act.raw}")
        return StepStatus.ERROR

    try:
        val = float(str(act.args or "").replace(",", ".").split()[0])
    except (ValueError, IndexError):
        interp.out.error(f"Could not parse {act.kind.upper()} threshold for {sensor}: {act.args}")
        return StepStatus.ERROR

    thresholds = getattr(interp, "_oql_thresholds", None)
    if thresholds is None:
        thresholds = {}
        setattr(interp, "_oql_thresholds", thresholds)
    entry = thresholds.setdefault(sensor, {"min": None, "max": None, "unit": ""})
    entry[act.kind] = val
    unit = _extract_unit(act.args)
    if unit:
        entry["unit"] = unit

    interp.out.step("    📏", f"{act.kind.upper()} {sensor} {val:g} {entry.get('unit') or ''}".strip())
    return StepStatus.PASSED


def _extract_unit(value: Any) -> str:
    text = str(value or "").strip()
    match = re.match(r"[-+]?\d+(?:[.,]\d+)?\s*(.*)$", text)
    return (match.group(1).strip() if match else "") or ""


def _resolve_live_val(interp: "OqlInterpreter", sensor: str) -> float | None:
    if sensor in interp.sensor_values:
        return interp._coerce_float(interp.sensor_values.get(sensor))

    base_sensor = sensor[1:] if sensor.startswith("Δ") else sensor
    if base_sensor in interp.sensor_values:
        return interp._coerce_float(interp.sensor_values.get(base_sensor))

    numeric = interp._coerce_float(interp.vars.get(sensor))
    if numeric is not None:
        return numeric
    numeric = interp._coerce_float(interp.vars.get(base_sensor))
    if numeric is not None:
        return numeric

    if interp.mode == "execute":
        try:
            interp._refresh_sensors_from_firmware()
        except Exception as exc:
            interp.out.warn(f"Could not refresh sensors before VAL {sensor}: {exc}")
        if sensor in interp.sensor_values:
            return interp._coerce_float(interp.sensor_values.get(sensor))
        if base_sensor in interp.sensor_values:
            return interp._coerce_float(interp.sensor_values.get(base_sensor))

    return None


def _evaluate_val_thresholds(interp: "OqlInterpreter", sensor: str, val: float, unit: str) -> "StepStatus":
    from oqlos.core.base import StepStatus

    thresholds = getattr(interp, "_oql_thresholds", {}) or {}
    bounds = thresholds.get(sensor)
    if not bounds:
        return StepStatus.PASSED

    evaluated = getattr(interp, "_oql_thresholds_evaluated", None)
    if evaluated is not None:
        evaluated.add(sensor)

    min_val, max_val = bounds.get("min"), bounds.get("max")
    val = _auto_mock_threshold_value(interp, sensor, val, min_val, max_val)
    actual_unit = unit or bounds.get("unit") or ""
    if _within_thresholds(val, min_val, max_val):
        _report_threshold_pass(interp, sensor, val, actual_unit, min_val, max_val)
        return StepStatus.PASSED

    message = _threshold_message(sensor, val, actual_unit, min_val, max_val)
    interp.errors.append(message)
    interp.out.step("    ❌", f"{message} → FAIL")
    return StepStatus.FAILED


def _auto_mock_threshold_value(interp, sensor, val, min_val, max_val):
    if interp.mode != "dry-run" or not getattr(interp._sensor_eval, "_auto_mock", False):
        return val
    if min_val is not None and max_val is not None and not (min_val <= val <= max_val):
        val = (float(min_val) + float(max_val)) / 2.0
    elif min_val is not None and val < min_val:
        val = float(min_val)
    elif max_val is not None and val > max_val:
        val = float(max_val)
    else:
        return val
    interp.vars.set(sensor, val)
    interp.sensor_values[sensor] = val
    return val


def _within_thresholds(val, min_val, max_val) -> bool:
    return (min_val is None or val >= min_val) and (max_val is None or val <= max_val)


def _threshold_message(sensor, val, unit, min_val, max_val) -> str:
    return f"{sensor} = {val:g} {unit} outside [{min_val}, {max_val}]".strip()


def _report_threshold_pass(interp, sensor, val, unit, min_val, max_val) -> None:
    interp.out.step(
        "    ✅", f"{sensor} = {val:g} {unit} within [{min_val}, {max_val}]".strip()
    )


def _mock_missing_val(interp: "OqlInterpreter", sensor: str) -> float:
    """Dry-run automock dla VAL bez wartości: środek zadeklarowanych progów."""
    bounds = (getattr(interp, "_oql_thresholds", {}) or {}).get(sensor) or {}
    min_val = bounds.get("min")
    max_val = bounds.get("max")
    if min_val is not None and max_val is not None:
        return (float(min_val) + float(max_val)) / 2.0
    if min_val is not None:
        return float(min_val)
    if max_val is not None:
        return float(max_val)
    return 0.0


def exec_action_val(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Resolve VAL and evaluate any registered MIN/MAX thresholds."""
    from oqlos.core.base import StepStatus

    sensor = str(act.target or "").strip()
    unit = str(act.args or "").strip()
    delta_results = getattr(interp, "_oql_delta_results", {}) or {}
    if unit.lower() in {"bool", "boolean", "true/false"} or (not unit and sensor in delta_results):
        if sensor in delta_results:
            bool_val = bool(delta_results[sensor])
        elif isinstance(interp.vars.get(sensor), bool):
            bool_val = bool(interp.vars.get(sensor))
        elif interp.mode == "dry-run" and getattr(interp._sensor_eval, "_auto_mock", False):
            bool_val = True
        else:
            message = f"VAL {sensor}: missing boolean result for bool observation"
            interp.errors.append(message)
            interp.out.error(message)
            return StepStatus.FAILED
        interp.vars.set(sensor, bool_val)
        interp.out.step("    📊", f"VAL [{sensor}] = {'true' if bool_val else 'false'} {unit or 'bool'}".strip())
        return StepStatus.PASSED if bool_val else StepStatus.FAILED

    val = _resolve_live_val(interp, sensor)
    if val is None and interp.mode == "dry-run" and getattr(interp._sensor_eval, "_auto_mock", False):
        val = _mock_missing_val(interp, sensor)
        interp.out.step("    🎭", f"VAL [{sensor}] automock = {val:g} (dry-run)")
    if val is None:
        has_threshold = bool((getattr(interp, "_oql_thresholds", {}) or {}).get(sensor))
        if has_threshold:
            # Próg zadeklarowany, ale bez realnego odczytu = nie da się ocenić
            # bramki → twardy błąd (gwarancja „brak fałszywego PASS").
            message = f"VAL {sensor}: missing real sensor/variable value for threshold evaluation"
            interp.errors.append(message)
            interp.out.error(message)
            return StepStatus.FAILED
        # VAL bez progu = tylko zapis pomiaru do protokołu. Brak odczytu w
        # execute to ostrzeżenie (nie ma bramki do oblania), nie błąd.
        message = f"VAL {sensor}: brak odczytu (pomiar bez progu — pominięto zapis)"
        interp.warnings.append(message)
        interp.out.warn(message)
        return StepStatus.PASSED

    interp.vars.set(sensor, val)
    interp.sensor_values[sensor] = float(val)
    interp.out.step("    📊", f"VAL [{sensor}] = {val:g} {unit}".strip())
    return _evaluate_val_thresholds(interp, sensor, float(val), unit)


def exec_action_log(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute LOG action."""
    interp.out.info(interp.vars.interpolate(act.args or act.raw))
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def exec_action_error(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute ERROR action."""
    message = interp.vars.interpolate(act.args or act.raw)
    interp.errors.append(message)
    interp.out.error(message)
    from oqlos.core.base import StepStatus
    return StepStatus.FAILED


def exec_action_else(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute inline ELSE ERROR/INFO/WARNING action."""
    from oqlos.core.base import StepStatus

    cond = act.condition or OqlCondition()
    severity = (cond.on_fail or "INFO").upper()
    message = interp.vars.interpolate(cond.fail_message or act.args or act.raw)

    if severity == "ERROR":
        interp.errors.append(message)
        interp.out.error(message)
        return StepStatus.FAILED
    if severity == "WARNING":
        interp.warnings.append(message)
        interp.out.warn(message)
        return StepStatus.WARNING

    interp.out.info(message)
    return StepStatus.PASSED


def exec_action_sample(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute SAMPLE action as dry-run sampling metadata."""
    state = (act.method or "").strip().upper() or (act.args.split()[0].upper() if act.args else "START")
    current = interp.sensor_values.get(act.target)
    if current is None:
        current = interp._coerce_float(interp.vars.get(act.target))
    interp.sensor_values.setdefault(act.target, 0.0 if current is None else float(current))
    interp.vars.set(f"sample:{act.target}", state)
    interp.out.step("    🧪", f"SAMPLE {act.target} {act.args or state}")
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def _resolve_numeric_token(interp: "OqlInterpreter", token: str) -> float:
    """Resolve a FUNC argument as a numeric literal, variable, or sampled sensor."""
    key = str(token or "").strip()
    if not key:
        return 0.0

    if key in interp.sensor_values:
        return float(interp.sensor_values[key])

    interpolated = interp.vars.interpolate(key)
    numeric = interp._coerce_float(interpolated)
    if numeric is not None:
        return float(numeric)

    value = interp.vars.get(key)
    numeric = interp._coerce_float(value)
    if numeric is not None:
        return float(numeric)

    return 0.0


def _func_avg(values: list[float]) -> float:
    """Calculate average of values."""
    return sum(values) / len(values) if values else 0.0


def _func_sum(values: list[float]) -> float:
    """Calculate sum of values."""
    return sum(values)


def _func_reduce_or_zero(values: list[float], reducer) -> float:
    return reducer(values) if values else 0.0


def _func_sub(values: list[float]) -> float:
    """Subtract remaining values from first value."""
    return values[0] - sum(values[1:]) if values else 0.0


def _func_div(values: list[float], interp: "OqlInterpreter", target: str) -> float:
    """Divide values sequentially with zero check."""
    if not values:
        return 0.0
    result = values[0]
    for divisor in values[1:]:
        if divisor == 0:
            interp.out.warn(f"FUNC {target}: division by zero in dry-run, keeping result at 0")
            return 0.0
        result /= divisor
    return result


def _func_mul(values: list[float]) -> float:
    """Multiply all values."""
    result = 1.0
    for value in values:
        result *= value
    return result


_func_add = _func_sum


# Dispatch table for FUNC handlers: method -> handler function
_FUNC_HANDLERS: dict[str, callable] = {
    "AVG": _func_avg,
    "SUM": _func_sum,
    "MIN": lambda values: _func_reduce_or_zero(values, min),
    "MAX": lambda values: _func_reduce_or_zero(values, max),
    "SUB": _func_sub,
    "DIV": _func_div,
    "MUL": _func_mul,
    "ADD": _func_add,
}


def exec_action_func(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute FUNC action using simple arithmetic over literals and variables."""
    from oqlos.core.base import StepStatus

    method = str(act.method or "").strip().upper()
    tokens = [token.strip() for token in str(act.args or "").split(",") if token.strip()]
    values = [_resolve_numeric_token(interp, token) for token in tokens]

    handler = _FUNC_HANDLERS.get(method)
    if handler is None:
        interp.out.warn(f"Unknown FUNC method: {method}")
        return StepStatus.ERROR

    try:
        if method == "DIV":
            result = handler(values, interp, act.target)
        else:
            result = handler(values)
    except Exception as exc:
        interp.out.error(f"FUNC {act.target} failed: {exc}")
        return StepStatus.ERROR

    interp.vars.set(act.target, result)
    interp.sensor_values[act.target] = result
    interp.out.step("    ∑", f"FUNC {act.target} = {result}")
    return StepStatus.PASSED


def exec_action_goto(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute GOTO action by skipping the rest of the current goal."""
    interp.vars.set("last_goto", act.target)
    interp.out.step("    ↪", f"GOTO {act.target}")
    interp._goal_skipped = True
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def exec_action_api(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute API_* action with deterministic dry-run responses."""
    endpoint = interp.vars.interpolate(act.args or "")
    method = str(act.method or "API_GET").upper()
    response = _mock_api_response(interp, endpoint)
    interp.vars.set("api.last.method", method)
    interp.vars.set("api.last.path", endpoint)
    interp.vars.set("api.last.status", 200)
    interp.vars.set("api.last.response", response)
    interp.out.step("    🌐", f"{method} {endpoint} -> 200 (simulated)")
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def exec_action_expect(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute EXPECT_* diagnostics as dry-run discovery checks."""
    tokens = _drop_command_token(act)
    label = tokens[0] if tokens else (act.method or "expect")
    _mark_success(interp, label)
    interp.out.step("    🔎", f"{act.method} {', '.join(tokens)} (simulated)")
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def _assert_status(interp: "OqlInterpreter", act: OqlAction, tokens: list[str]) -> "StepStatus":
    """Handle ASSERT_STATUS: verify HTTP status code."""
    from oqlos.core.base import StepStatus
    expected = int(_coerce_expected_value(tokens[0] if tokens else 200) or 200)
    actual = int(_coerce_expected_value(interp.vars.get("api.last.status")) or 0)
    if actual != expected:
        return _record_failure(interp, "api.status", f"Expected HTTP {expected}, got {actual}")
    interp.out.step("    ✅", f"ASSERT_STATUS {expected}")
    return StepStatus.PASSED


def _assert_json(interp: "OqlInterpreter", act: OqlAction, tokens: list[str]) -> "StepStatus":
    """Handle ASSERT_JSON: verify JSON path value."""
    from oqlos.core.base import StepStatus
    if len(tokens) < 2:
        return _record_failure(interp, "api.json", f"Malformed ASSERT_JSON: {act.raw}")
    path = tokens[0]
    operator = tokens[1] if len(tokens) > 2 else "=="
    expected = tokens[2] if len(tokens) > 2 else tokens[1]
    actual = _get_nested_value(interp.vars.get("api.last.response") or {}, path)
    if not _compare_values(actual, operator, expected):
        return _record_failure(
            interp,
            path,
            f"ASSERT_JSON {path} {operator} {expected} failed for {actual}",
        )
    interp.out.step("    ✅", f"ASSERT_JSON {path} {operator} {expected}")
    return StepStatus.PASSED


def _assert_sensor(interp: "OqlInterpreter", act: OqlAction, tokens: list[str]) -> "StepStatus":
    """Handle ASSERT_SENSOR: verify sensor condition."""
    from oqlos.core.base import StepStatus
    if len(tokens) < 3:
        return _record_failure(interp, "sensor", f"Malformed ASSERT_SENSOR: {act.raw}")
    sensor, operator, raw_value = tokens[:3]
    unit = tokens[3] if len(tokens) > 3 else ""
    numeric = interp._coerce_float(raw_value)
    cond = OqlCondition(
        sensor=sensor,
        operator=operator,
        value=numeric,
        unit=unit,
        on_fail="ERROR",
        fail_message=f"ASSERT_SENSOR failed: {sensor} {operator} {raw_value}",
    )
    status = interp._evaluate_condition(OqlAction(kind="condition", condition=cond, args=raw_value))
    if status == StepStatus.PASSED:
        _mark_success(interp, sensor)
    else:
        interp.vars.set(f"failure:{sensor}", True)
    return status


def _assert_valve(interp: "OqlInterpreter", act: OqlAction, tokens: list[str]) -> "StepStatus":
    """Handle ASSERT_VALVE: verify valve state."""
    from oqlos.core.base import StepStatus
    if len(tokens) < 2:
        return _record_failure(interp, "valve", f"Malformed ASSERT_VALVE: {act.raw}")
    target, expected_token = tokens[:2]
    actual = _lookup_peripheral_state(interp, target)
    expected = _normalize_bool(expected_token)
    actual_bool = _normalize_bool(actual)
    if expected is None or actual_bool is None or actual_bool != expected:
        return _record_failure(
            interp,
            target,
            f"ASSERT_VALVE {target} expected {expected_token}, got {actual}",
        )
    _mark_success(interp, target)
    interp.out.step("    ✅", f"ASSERT_VALVE {target} == {expected}")
    return StepStatus.PASSED


# Dispatch table for ASSERT handlers: method -> handler function
_ASSERT_HANDLERS: dict[str, callable] = {
    "ASSERT_STATUS": _assert_status,
    "ASSERT_JSON": _assert_json,
    "ASSERT_SENSOR": _assert_sensor,
    "ASSERT_VALVE": _assert_valve,
}


def exec_action_assert(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute ASSERT_* actions for dry-run diagnostics and API checks."""
    from oqlos.core.base import StepStatus

    method = str(act.method or "").upper()
    tokens = _drop_command_token(act)

    handler = _ASSERT_HANDLERS.get(method)
    if handler:
        return handler(interp, act, tokens)

    return _record_failure(interp, method.lower(), f"Unsupported assert action: {act.raw}")


def exec_action_shell(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute shell/export helpers in dry-run mode."""
    tokens = _drop_command_token(act)
    method = str(act.method or "").upper()

    if method == "GET_SENSOR":
        sensor = tokens[0] if tokens else "sensor"
        value = interp.sensor_values.get(sensor)
        if value is None:
            value = {"nc-sensor": 2500.0, "sc-sensor": 2500.0, "wc-sensor": 2500.0}.get(sensor, 1.0)
            interp.sensor_values[sensor] = value
        interp.vars.set(sensor, value)
        interp.out.step("    📡", f"GET_SENSOR {sensor} -> {value}")
        from oqlos.core.base import StepStatus
        return StepStatus.PASSED

    if method == "SAVE_JSON":
        target = tokens[0] if tokens else "json"
        interp.vars.set(target, interp.vars.get("api.last.response") or {})
        interp.out.step("    💾", f"SAVE_JSON {target}")
        from oqlos.core.base import StepStatus
        return StepStatus.PASSED

    if method == "SHELL_EXPORT":
        key = tokens[0] if tokens else "EXPORT"
        value = tokens[1] if len(tokens) > 1 else ""
        exports = interp.vars.get("shell_exports") or {}
        if not isinstance(exports, dict):
            exports = {}
        exports = dict(exports)
        exports[key] = value
        interp.vars.set("shell_exports", exports)
        interp.vars.set(key, value)
        interp.out.step("    🐚", f"SHELL_EXPORT {key}={value}")
        from oqlos.core.base import StepStatus
        return StepStatus.PASSED

    return _record_failure(interp, method.lower(), f"Unsupported shell action: {act.raw}")


def exec_action_var_set(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute VAR assignment action."""
    val = interp.vars.interpolate(act.args)
    interp.vars.set(act.target, val)
    interp.out.step("    📌", f"VAR {act.target} = {val}")
    from oqlos.core.base import StepStatus
    return StepStatus.PASSED


def exec_action_condition(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute condition action."""
    if interp.mode == "execute":
        interp._refresh_sensors_from_firmware()
    return interp._evaluate_condition(act)


def exec_action_if_fail_block(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute IF_FAIL block when a tracked diagnostic target has failed."""
    from oqlos.core.base import StepStatus

    if not bool(interp.vars.get(f"failure:{act.target}")):
        return StepStatus.PASSED

    for sub_act in act.then_actions:
        status = interp._execute_action(sub_act)
        if status not in (StepStatus.PASSED, StepStatus.SKIPPED):
            return status
    return StepStatus.PASSED


def exec_action_if_block(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute IF block action."""
    from oqlos.core.base import StepStatus

    # For basic blocks (nested), stay internal
    if act.then_actions or act.else_actions:
        cond_status = interp._evaluate_condition(act)
        target_actions = act.then_actions if cond_status == StepStatus.PASSED else act.else_actions
        for sub_act in target_actions:
            status = interp._execute_action(sub_act)
            if status not in (StepStatus.PASSED, StepStatus.SKIPPED):
                return status
        return StepStatus.PASSED

    # For Flat DSL - if condition fails, skip the rest of the current goal
    cond_status = interp._evaluate_condition(act)
    if cond_status != StepStatus.PASSED:
        interp.out.info(f"Condition not met: {act.raw} — skipping rest of goal")
        interp._goal_skipped = True

    return StepStatus.PASSED


def exec_action_loop_block(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute LOOP block action."""
    from oqlos.core.base import StepStatus, VariableStore

    method = act.method or "times"
    interp.out.step("    🔄", f"LOOP {method.upper()}: {act.raw}")
    interp._loop_break = False

    max_iters = 1000
    iteration = 0

    # Create scoped variable store for loop
    old_vars = interp.vars
    interp.vars = VariableStore(parent=old_vars)

    try:
        if method == "times":
            count = int(act.args) if act.args.isdigit() else 1
            for i in range(count):
                interp.vars.set("ITER", i)  # Expose current iteration
                for sub_act in act.loop_actions:
                    status = interp._execute_action(sub_act)
                    if getattr(interp, "_loop_break", False):
                        interp._loop_break = False
                        return StepStatus.PASSED
                    if status not in (StepStatus.PASSED, StepStatus.SKIPPED):
                        return status
            return StepStatus.PASSED

        if method == "while":
            while interp._evaluate_condition(act) == StepStatus.PASSED:
                iteration += 1
                if iteration > max_iters:
                    interp.out.error(f"Loop safety limit reached ({max_iters} iters)")
                    return StepStatus.ERROR

                for sub_act in act.loop_actions:
                    status = interp._execute_action(sub_act)
                    if getattr(interp, "_loop_break", False):
                        interp._loop_break = False
                        return StepStatus.PASSED
                    if status not in (StepStatus.PASSED, StepStatus.SKIPPED):
                        return status
            return StepStatus.PASSED
    finally:
        interp.vars = old_vars

    return StepStatus.PASSED


def exec_action_endloop(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute REPEAT STOP as a break for the current loop."""
    from oqlos.core.base import StepStatus

    interp._loop_break = True
    interp.out.step("    🔚", "REPEAT STOP")
    return StepStatus.PASSED


def exec_action_set(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute SET action with intelligent dispatch."""
    from oqlos.core.base import StepStatus

    value = interp.vars.interpolate((act.args or "").strip())
    target_lower = (act.target or "").strip().lower()
    interp.vars.set(act.target, value)

    motor2_status = _try_exec_motor2_set(interp, target_lower, value)
    if motor2_status is not None:
        return motor2_status

    if target_lower in {"wait", "delay", "pause", "timeout"}:
        return _exec_set_wait(interp, act, value)

    if interp.mode == "execute":
        if interp._resolve_peripheral_id(act.target or "") is not None:
            result = interp._exec_set_peripheral(act, value)
            if result is not None:
                return result
    interp.out.step("    ⚙️", _format_set_command(act.target, value))
    return StepStatus.PASSED



def _exec_set_wait(interp: "OqlInterpreter", act: OqlAction, value: str) -> "StepStatus":
    """Handle SET wait/delay/pause/timeout."""
    from oqlos.core.base import StepStatus

    secs = parse_wait_secs(value)
    if interp.mode == "dry-run":
        interp.out.step("    ⏳", f"{_format_set_command(act.target, value)} (simulated)")
    elif interp._skip_waits:
        interp.out.step("    ⏳", f"{_format_set_command(act.target, value)} (skipped)")
    else:
        _do_sleep(interp, secs, _format_set_command(act.target, value))
    return StepStatus.PASSED


def exec_action_action(interp: "OqlInterpreter", act: OqlAction) -> "StepStatus":
    """Execute generic ACTION."""
    from oqlos.core.base import StepStatus

    args_interpolated = interp.vars.interpolate(act.args)
    if interp.mode == "execute":
        return interp._execute_firmware_action(act, args_interpolated)
    interp.out.step("    →", f"{act.target}.{act.method} {args_interpolated}")
    return StepStatus.PASSED


# Action dispatch table mapping action kinds to handler functions
ACTION_HANDLERS = {
    "action": exec_action_action,
    "task": exec_action_task,
    "set": exec_action_set,
    "save": exec_action_save,
    "wait": exec_action_wait,
    "wait_until": exec_action_wait_until,
    "if_delta_in": exec_action_if_delta_in,
    "if_predelta_in": exec_action_if_predelta_in,
    "calibrate_pressure": exec_action_calibrate_pressure,
    "pressure": exec_action_pressure,
    "min": exec_action_min_max,
    "max": exec_action_min_max,
    "val": exec_action_val,
    "log": exec_action_log,
    "error": exec_action_error,
    "else": exec_action_else,
    "sample": exec_action_sample,
    "func": exec_action_func,
    "goto": exec_action_goto,
    "api": exec_action_api,
    "expect": exec_action_expect,
    "assert": exec_action_assert,
    "shell": exec_action_shell,
    "condition": exec_action_condition,
    "if_else": exec_action_condition,
    "if_block": exec_action_if_block,
    "if_fail_block": exec_action_if_fail_block,
    "loop_block": exec_action_loop_block,
    "endloop": exec_action_endloop,
    "var_set": exec_action_var_set,
}
