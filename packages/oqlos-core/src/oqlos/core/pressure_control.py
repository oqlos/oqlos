"""Pneumatic calibration and closed-loop adaptive pressure controller.

Manages the shared low-pressure (LP) circuit defined in ``hui-profiles.oql``:
- ``valve-5`` + ``PUMP`` for positive pressure (pressurization)
- ``valve-6`` + ``PUMP`` for negative pressure (vacuum)
- ``valve-4`` (pump OFF) for passive atmospheric bleed / overshoot trim

Safety guarantees:
1. Mutual exclusion: never energize ``valve-4``, ``valve-5``, and ``valve-6`` together;
   stop ``PUMP`` and close competing LP valves before opening any LP valve.
2. Cleanup on exit: ``finally`` always stops ``PUMP`` and closes ``valve-4``,
   ``valve-5``, and ``valve-6``, leaving non-LP valves (such as dummy-head seal
   ``valve-2``) untouched.
3. Hard safety limits: abort immediately if a fresh reading is missing or outside
   ``[limit_min, limit_max]``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import math
import time

LP_VALVES: dict[str, str] = {
    "pressurize": "valve-5",
    "vacuum": "valve-6",
    "bleed": "valve-4",
}

_PRESSURE_SCALE_TO_MBAR: dict[str, float] = {
    "pa": 0.01,
    "hpa": 1.0,
    "mbar": 1.0,
    "kpa": 10.0,
    "bar": 1000.0,
}


def pressure_scale_to_mbar(unit: str | None) -> float:
    """Factor to convert a value in ``unit`` to ``mbar`` (1 mbar == 100 Pa)."""
    if not unit:
        return 1.0
    factor = _PRESSURE_SCALE_TO_MBAR.get(str(unit).strip().lower())
    if factor is None:
        raise ValueError(f"Unsupported pressure unit: {unit!r}")
    return factor


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _require_pressure_in_limits(
    value: float | None,
    *,
    sensor: str,
    unit: str,
    limit_min: float,
    limit_max: float,
    phase: str,
) -> float:
    if value is None or not math.isfinite(float(value)):
        raise RuntimeError(f"{phase} {sensor}: brak ważnego odczytu liczbowego")
    numeric = float(value)
    if numeric < limit_min or numeric > limit_max:
        raise RuntimeError(
            f"{phase} {sensor}: przekroczony limit bezpieczeństwa "
            f"{numeric:.3g} {unit} poza {limit_min:g}..{limit_max:g} {unit}"
        )
    return numeric


@dataclass
class PressureCalibration:
    """Identified pneumatic characteristics of the rig + mounted mask in ``unit``."""

    unit: str = "mbar"
    ambient: float = 0.0
    pressurize_gain_per_pct: float = 0.05
    vacuum_gain_per_pct: float = 0.05
    bleed_decay_rate: float = 0.6
    pressurize_coast_s: float = 0.25
    vacuum_coast_s: float = 0.25
    bleed_coast_s: float = 0.15
    calibrated: bool = False

    def to_dict(self) -> dict[str, float | bool | str]:
        return asdict(self)


def create_default_calibration(unit: str = "mbar") -> PressureCalibration:
    """Conservative default model used when PRESSURE runs without calibration."""
    scale = 1.0 / pressure_scale_to_mbar(unit)
    return PressureCalibration(
        unit=unit or "mbar",
        ambient=0.0,
        pressurize_gain_per_pct=0.05 * scale,
        vacuum_gain_per_pct=0.05 * scale,
        bleed_decay_rate=0.6,
        pressurize_coast_s=0.25,
        vacuum_coast_s=0.25,
        bleed_coast_s=0.15,
        calibrated=False,
    )


class _LpActuatorSession:
    """Mutual-exclusion controller over pump + valve-4/5/6 with guaranteed safe shutdown."""

    def __init__(
        self,
        *,
        set_pump: Callable[[float], None],
        set_valve: Callable[[str, bool], None],
        min_power_pct: float,
        max_power_pct: float,
        set_valve_and_pump: Callable[[str, bool, float], None] | None = None,
    ) -> None:
        self._set_pump = set_pump
        self._set_valve = set_valve
        self._set_valve_and_pump = set_valve_and_pump
        self._max_power_pct = _clamp(max_power_pct, 10.0, 100.0)
        self._min_power_pct = min(float(min_power_pct), self._max_power_pct)
        self._active_mode = "idle"
        self._active_power = 0.0
        self._open_valves: set[str] = set()
        self.adjustments = 0

    @property
    def active_mode(self) -> str:
        return self._active_mode

    @property
    def active_power(self) -> float:
        return self._active_power

    @property
    def min_power_pct(self) -> float:
        return self._min_power_pct

    @property
    def max_power_pct(self) -> float:
        return self._max_power_pct

    def stop_all(self) -> None:
        if self._set_valve_and_pump is not None and self._active_power > 0 and self._open_valves:
            first_valve = next(iter(self._open_valves))
            self._set_valve_and_pump(first_valve, False, 0.0)
            self._active_power = 0.0
            self._open_valves.discard(first_valve)
        if self._active_power > 0:
            self._set_pump(0.0)
            self._active_power = 0.0
        for valve in list(self._open_valves):
            self._set_valve(valve, False)
            self._open_valves.discard(valve)
        self._active_mode = "idle"

    def shutdown_safe(self) -> None:
        """Stop pump and close all 3 LP valves (even if opened prior to controller)."""
        self._set_pump(0.0)
        self._active_power = 0.0
        for valve in LP_VALVES.values():
            self._set_valve(valve, False)
        self._open_valves.clear()
        self._active_mode = "idle"

    def engage(self, mode: str, power_pct: float = 0.0) -> None:
        if mode == "idle":
            if self._active_mode != "idle" or self._active_power > 0 or self._open_valves:
                self.stop_all()
            return

        target_valve = LP_VALVES[mode]
        clamped_power = 0.0 if mode == "bleed" else _clamp(power_pct, self._min_power_pct, self._max_power_pct)

        if self._active_mode != mode:
            if self._active_power > 0:
                self._set_pump(0.0)
                self._active_power = 0.0
            for valve in list(self._open_valves):
                if valve != target_valve:
                    self._set_valve(valve, False)
                    self._open_valves.discard(valve)
            need_open = target_valve not in self._open_valves
            need_pump = mode != "bleed" and abs(clamped_power - self._active_power) >= 8.0
            if need_open and need_pump and self._set_valve_and_pump is not None:
                rounded = float(round(clamped_power))
                self._set_valve_and_pump(target_valve, True, rounded)
                self._open_valves.add(target_valve)
                self._active_mode = mode
                self._active_power = rounded
                self.adjustments += 2
                return
            if need_open:
                self._set_valve(target_valve, True)
                self._open_valves.add(target_valve)
            self._active_mode = mode
            self.adjustments += 1

        if mode != "bleed" and abs(clamped_power - self._active_power) >= 8.0:
            rounded = float(round(clamped_power))
            self._set_pump(rounded)
            self._active_power = rounded
            self.adjustments += 1


def _bleed_to_ambient(
    *,
    session: _LpActuatorSession,
    read: Callable[[], float | None],
    sleep: Callable[[float], None],
    now: Callable[[], float],
    sensor: str,
    unit: str,
    limit_min: float,
    limit_max: float,
    every_s: float,
    max_bleed_s: float,
    band: float,
) -> float:
    session.engage("bleed", 0.0)
    started = now()
    p = _require_pressure_in_limits(
        read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
    )
    while abs(p) > band and (now() - started) < max_bleed_s:
        remaining = max_bleed_s - (now() - started)
        if remaining <= 0:
            break
        sleep(min(every_s, remaining))
        p = _require_pressure_in_limits(
            read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
        )
    session.stop_all()
    sleep(min(0.2, max(0.05, every_s)))
    return _require_pressure_in_limits(
        read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
    )


def _run_calibration_pulse(
    *,
    session: _LpActuatorSession,
    mode: str,
    cal_power: float,
    start_pressure: float,
    delta_goal: float,
    direction: int,
    read: Callable[[], float | None],
    sleep: Callable[[float], None],
    now: Callable[[], float],
    sensor: str,
    unit: str,
    limit_min: float,
    limit_max: float,
    every_s: float,
    max_drive_s: float,
    min_response: float,
    scale_to_mbar: float,
) -> tuple[float, float, float]:
    """Drive one calibration pulse (`+` or `-`) and identify gain + coast time."""
    session.engage(mode, cal_power)
    pulse_start = now()
    p = start_pressure
    while (now() - pulse_start) < max_drive_s:
        remaining = max_drive_s - (now() - pulse_start)
        if remaining <= 0:
            break
        sleep(min(every_s, remaining))
        p = _require_pressure_in_limits(
            read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
        )
        moved = direction * (p - start_pressure)
        safe_ceiling = limit_max - 0.1 * abs(limit_max) if direction > 0 else limit_min + 0.1 * abs(limit_min)
        if moved >= delta_goal or (direction > 0 and p >= safe_ceiling) or (direction < 0 and p <= safe_ceiling):
            break

    drive_s = max(now() - pulse_start, 0.05)
    p_stop = p
    session.stop_all()
    sleep(min(0.35, max(0.15, every_s)))
    p_settled = _require_pressure_in_limits(
        read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
    )

    net_move = direction * (p_settled - start_pressure)
    if net_move < min_response:
        raise RuntimeError(
            f"CALIBRATE_PRESSURE {sensor}: brak odpowiedzi toru '{mode}' "
            f"({start_pressure:.2f} → {p_settled:.2f} {unit}); sprawdź szczelność maski, pompę i {LP_VALVES[mode]}"
        )
    scale_inv = 1.0 / scale_to_mbar
    gain_per_pct = _clamp(net_move / (drive_s * max(cal_power, 1.0)), 0.002 * scale_inv, 2.0 * scale_inv)
    active_rate = abs(p_stop - start_pressure) / drive_s
    coast_move = max(0.0, direction * (p_settled - p_stop))
    coast_s = _clamp(coast_move / max(active_rate, 0.1 * scale_inv), 0.05, 1.5)
    return p_settled, gain_per_pct, coast_s


def calibrate_pressure_channel(
    *,
    sensor: str,
    unit: str,
    limit_min: float,
    limit_max: float,
    every_s: float,
    timeout_s: float,
    read: Callable[[], float | None],
    sleep: Callable[[float], None],
    set_pump: Callable[[float], None],
    set_valve: Callable[[str, bool], None],
    max_power_pct: float = 100.0,
    min_power_pct: float = 25.0,
    now: Callable[[], float] = time.monotonic,
    set_valve_and_pump: Callable[[str, bool, float], None] | None = None,
) -> PressureCalibration:
    """Identify vacuum, passive bleed, and positive-pressure response with the mounted mask."""
    scale = pressure_scale_to_mbar(unit)
    to_unit = lambda mbar: mbar / scale  # noqa: E731
    session = _LpActuatorSession(
        set_pump=set_pump,
        set_valve=set_valve,
        min_power_pct=min_power_pct,
        max_power_pct=max_power_pct,
        set_valve_and_pump=set_valve_and_pump,
    )
    started = now()
    try:
        p0 = _require_pressure_in_limits(
            read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
        )
        if abs(p0) > to_unit(0.5):
            ambient = _bleed_to_ambient(
                session=session, read=read, sleep=sleep, now=now, sensor=sensor, unit=unit,
                limit_min=limit_min, limit_max=limit_max, every_s=every_s, max_bleed_s=1.5, band=to_unit(0.3),
            )
        else:
            ambient = p0

        cal_power = min(50.0, session.max_power_pct)
        vac_goal = min(to_unit(4.0), max(to_unit(0.8), 0.4 * abs(limit_min - ambient)))
        p_vac_settled, vac_gain, vac_coast = _run_calibration_pulse(
            session=session, mode="vacuum", cal_power=cal_power, start_pressure=ambient,
            delta_goal=vac_goal, direction=-1, read=read, sleep=sleep, now=now,
            sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max,
            every_s=every_s, max_drive_s=min(2.0, max(0.5, timeout_s * 0.2)),
            min_response=to_unit(0.2), scale_to_mbar=scale,
        )

        session.engage("bleed", 0.0)
        bleed_start = now()
        p_bleed = p_vac_settled
        bleed_stop_band = max(to_unit(0.4), 0.35 * abs(p_vac_settled - ambient))
        while (now() - bleed_start) < min(2.0, max(0.4, timeout_s * 0.2)):
            if abs(p_bleed - ambient) <= bleed_stop_band:
                break
            sleep(min(every_s, 0.2))
            p_bleed = _require_pressure_in_limits(
                read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
            )
        bleed_s = max(now() - bleed_start, 0.05)
        p_bleed_end = p_bleed
        session.stop_all()
        sleep(min(0.25, max(0.1, every_s)))
        p_bleed_settled = _require_pressure_in_limits(
            read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="CALIBRATE_PRESSURE",
        )
        start_gap = max(abs(p_vac_settled - ambient), to_unit(0.1))
        end_gap = max(abs(p_bleed_end - ambient), to_unit(0.05))
        bleed_decay = _clamp(-math.log(min(1.0, end_gap / start_gap)) / bleed_s, 0.05, 10.0) if end_gap < start_gap else 0.35
        bleed_coast = _clamp(
            max(0.0, abs(p_bleed_end - ambient) - abs(p_bleed_settled - ambient))
            / max(abs(p_bleed_end - p_vac_settled) / bleed_s, to_unit(0.1)),
            0.05,
            1.0,
        )

        if abs(p_bleed_settled - ambient) > to_unit(0.5):
            p_bleed_settled = _bleed_to_ambient(
                session=session, read=read, sleep=sleep, now=now, sensor=sensor, unit=unit,
                limit_min=limit_min, limit_max=limit_max, every_s=every_s, max_bleed_s=1.5, band=to_unit(0.4),
            )

        if (now() - started) >= timeout_s:
            raise RuntimeError(f"CALIBRATE_PRESSURE timeout after {timeout_s:g}s")

        # Keep positive pulse <= +3.0 mbar (below Dräger FPS 7000 4.2 mbar exhalation valve).
        pos_goal = min(to_unit(3.0), max(to_unit(0.8), 0.4 * abs(limit_max - p_bleed_settled)))
        _, pos_gain, pos_coast = _run_calibration_pulse(
            session=session, mode="pressurize", cal_power=cal_power, start_pressure=p_bleed_settled,
            delta_goal=pos_goal, direction=1, read=read, sleep=sleep, now=now,
            sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max,
            every_s=every_s, max_drive_s=min(2.0, max(0.5, timeout_s * 0.2)),
            min_response=to_unit(0.2), scale_to_mbar=scale,
        )

        _bleed_to_ambient(
            session=session, read=read, sleep=sleep, now=now, sensor=sensor, unit=unit,
            limit_min=limit_min, limit_max=limit_max, every_s=every_s, max_bleed_s=2.0, band=to_unit(0.4),
        )
        return PressureCalibration(
            unit=unit,
            ambient=ambient,
            pressurize_gain_per_pct=pos_gain,
            vacuum_gain_per_pct=vac_gain,
            bleed_decay_rate=bleed_decay,
            pressurize_coast_s=pos_coast,
            vacuum_coast_s=vac_coast,
            bleed_coast_s=bleed_coast,
            calibrated=True,
        )
    finally:
        session.shutdown_safe()


def _select_control_mode(err: float, pressure: float, ambient: float, tolerance: float) -> str:
    if abs(target_gap := (ambient - pressure)) >= 0 and abs(pressure + err - ambient) <= tolerance:
        _ = target_gap
        return "bleed"
    if err > 0 and pressure < ambient and (pressure + err) <= ambient + tolerance:
        return "bleed"
    if err < 0 and pressure > ambient and (pressure + err) >= ambient - tolerance:
        return "bleed"
    return "pressurize" if err > 0 else "vacuum"


def _adapt_model_online(
    cal: PressureCalibration,
    *,
    mode: str,
    active_power: float,
    prev_p: float,
    curr_p: float,
    dt_s: float,
    scale_to_mbar: float,
) -> None:
    if dt_s < 0.08:
        return
    inv_scale = 1.0 / scale_to_mbar
    dp = curr_p - prev_p
    alpha = 0.35
    if mode == "pressurize" and dp > 0.02 * inv_scale and active_power > 0:
        obs_gain = _clamp(dp / (dt_s * active_power), 0.002 * inv_scale, 2.0 * inv_scale)
        cal.pressurize_gain_per_pct = (1.0 - alpha) * cal.pressurize_gain_per_pct + alpha * obs_gain
    elif mode == "vacuum" and dp < -0.02 * inv_scale and active_power > 0:
        obs_gain = _clamp((-dp) / (dt_s * active_power), 0.002 * inv_scale, 2.0 * inv_scale)
        cal.vacuum_gain_per_pct = (1.0 - alpha) * cal.vacuum_gain_per_pct + alpha * obs_gain
    elif mode == "bleed":
        g0 = max(abs(prev_p - cal.ambient), 0.05 * inv_scale)
        g1 = max(abs(curr_p - cal.ambient), 0.02 * inv_scale)
        if g1 < g0 * 0.98:
            obs_decay = _clamp(-math.log(g1 / g0) / dt_s, 0.05, 10.0)
            cal.bleed_decay_rate = (1.0 - alpha) * cal.bleed_decay_rate + alpha * obs_decay


def control_pressure_to_target(
    *,
    sensor: str,
    target: float,
    tolerance: float,
    unit: str,
    limit_min: float,
    limit_max: float,
    every_s: float,
    timeout_s: float,
    calibration: PressureCalibration | None,
    read: Callable[[], float | None],
    sleep: Callable[[float], None],
    set_pump: Callable[[float], None],
    set_valve: Callable[[str, bool], None],
    max_power_pct: float = 100.0,
    min_power_pct: float = 25.0,
    now: Callable[[], float] = time.monotonic,
    set_valve_and_pump: Callable[[str, bool, float], None] | None = None,
) -> dict[str, object]:
    """Drive ``sensor`` to ``target ± tolerance`` using calibrated adaptive PWM + valve control."""
    if target < limit_min or target > limit_max:
        raise RuntimeError(f"PRESSURE {sensor}: cel {target:g} {unit} poza LIMIT {limit_min:g}..{limit_max:g} {unit}")

    cal = calibration if calibration is not None else create_default_calibration(unit)
    scale = pressure_scale_to_mbar(unit)
    inv_scale = 1.0 / scale
    session = _LpActuatorSession(
        set_pump=set_pump,
        set_valve=set_valve,
        min_power_pct=min_power_pct,
        max_power_pct=max_power_pct,
        set_valve_and_pump=set_valve_and_pump,
    )
    started = now()
    polls = 0
    prev_p: float | None = None
    prev_t: float | None = None
    last_p: float | None = None

    try:
        while True:
            t_read = now()
            p = _require_pressure_in_limits(
                read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="PRESSURE",
            )
            polls += 1
            last_p = p

            if prev_p is not None and prev_t is not None and session.active_mode != "idle":
                _adapt_model_online(
                    cal, mode=session.active_mode, active_power=session.active_power,
                    prev_p=prev_p, curr_p=p, dt_s=t_read - prev_t, scale_to_mbar=scale,
                )
            prev_p, prev_t = p, t_read

            err = target - p
            if abs(err) <= tolerance:
                if session.active_mode != "idle":
                    session.stop_all()
                    sleep(min(0.3, max(every_s, 0.15)))
                    p = _require_pressure_in_limits(
                        read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="PRESSURE",
                    )
                    polls += 1
                    last_p = p
                if abs(target - p) <= tolerance:
                    return {
                        "value": p,
                        "target": target,
                        "error": round(p - target, 6),
                        "polls": polls,
                        "elapsed_s": round(now() - started, 3),
                        "adjustments": session.adjustments,
                        "calibrated": cal.calibrated,
                        "calibration": cal,
                    }
                err = target - p

            elapsed = now() - started
            remaining = timeout_s - elapsed
            if remaining <= 0:
                raise RuntimeError(
                    f"PRESSURE timeout after {timeout_s:g}s: {sensor}={last_p:.3g} {unit}, "
                    f"cel {target:g} ± {tolerance:g} {unit} ({polls} odczyt.)"
                )

            mode = _select_control_mode(err, p, cal.ambient, tolerance)
            if session.active_mode == mode:
                if mode == "pressurize":
                    rate = cal.pressurize_gain_per_pct * max(session.active_power, session.min_power_pct)
                    coast_s = cal.pressurize_coast_s
                elif mode == "vacuum":
                    rate = cal.vacuum_gain_per_pct * max(session.active_power, session.min_power_pct)
                    coast_s = cal.vacuum_coast_s
                else:
                    rate = cal.bleed_decay_rate * max(abs(p - cal.ambient), 0.1 * inv_scale)
                    coast_s = cal.bleed_coast_s

                # Stop early when predicted coast reaches the target band.
                if abs(err) <= max(tolerance * 0.8, rate * coast_s):
                    p_before_stop = p
                    session.stop_all()
                    sleep(min(0.3, max(every_s, 0.15), max(0.02, timeout_s - (now() - started))))
                    p_after = _require_pressure_in_limits(
                        read(), sensor=sensor, unit=unit, limit_min=limit_min, limit_max=limit_max, phase="PRESSURE",
                    )
                    polls += 1
                    last_p = p_after
                    prev_p, prev_t = p_after, now()
                    if rate > 0.05 * inv_scale:
                        obs_coast = _clamp(abs(p_after - p_before_stop) / rate, 0.05, 1.5)
                        if mode == "pressurize":
                            cal.pressurize_coast_s = 0.65 * cal.pressurize_coast_s + 0.35 * obs_coast
                        elif mode == "vacuum":
                            cal.vacuum_coast_s = 0.65 * cal.vacuum_coast_s + 0.35 * obs_coast
                        else:
                            cal.bleed_coast_s = 0.65 * cal.bleed_coast_s + 0.35 * obs_coast
                    continue

            fine_band = max(1.0 * inv_scale, 2.5 * tolerance)
            if abs(err) <= fine_band and session.active_mode == "idle":
                if mode == "bleed":
                    rate = cal.bleed_decay_rate * max(abs(p - cal.ambient), 0.1 * inv_scale)
                    pulse_s = _clamp((abs(err) * 0.7) / max(rate, 0.1 * inv_scale), 0.06, 0.5)
                    session.engage("bleed", 0.0)
                else:
                    gain = cal.pressurize_gain_per_pct if mode == "pressurize" else cal.vacuum_gain_per_pct
                    pulse_power = session.min_power_pct
                    pulse_s = _clamp((abs(err) * 0.75) / max(gain * pulse_power, 0.05 * inv_scale), 0.08, 0.6)
                    session.engage(mode, pulse_power)

                sleep(min(pulse_s, remaining))
                session.stop_all()
                settle_rem = timeout_s - (now() - started)
                if settle_rem > 0:
                    sleep(min(0.25, max(0.08, every_s * 0.6), settle_rem))
                continue

            if mode == "bleed":
                session.engage("bleed", 0.0)
            else:
                gain = cal.pressurize_gain_per_pct if mode == "pressurize" else cal.vacuum_gain_per_pct
                horizon_s = max(0.8, 2.5 * every_s)
                desired_power = _clamp(abs(err) / (gain * horizon_s), session.min_power_pct, session.max_power_pct)
                session.engage(mode, desired_power)

            step_rem = timeout_s - (now() - started)
            if step_rem <= 0:
                continue
            sleep(min(every_s, step_rem))
    finally:
        session.shutdown_safe()
