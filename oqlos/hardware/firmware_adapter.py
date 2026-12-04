"""
dsl/interpreter/firmware_adapter.py — HTTP bridge: OQL → Firmware Simulator (:8202)

Translates OQL actions into firmware API calls:
  → Pump.off         →  PUT /api/v1/peripherals/pump-main  {"currentValue": 0}
  → Pump.set 5       →  PUT /api/v1/peripherals/pump-main  {"currentValue": 5}
  → Valve.open        →  PUT /api/v1/peripherals/valve-inlet {"currentValue": 1}
  → Valve.close       →  PUT /api/v1/peripherals/valve-inlet {"currentValue": 0}

Also reads sensor values from firmware state for condition evaluation.
"""

from __future__ import annotations

import logging
from typing import Any

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore

from oqlos.config import get_settings
from oqlos.hardware.firmware_adapter_boundary import (
    FIRMWARE_OPERATION_ERRORS,
    HTTP_STATUS_ERRORS as _HTTP_STATUS_ERRORS,
    FirmwareAdapterError,
    FirmwareDependencyError,
    FirmwareRejectedError,
    extract_failure_message as _extract_failure_message,
    firmware_failure as _firmware_failure,
    parse_numeric as _parse_numeric,
    response_mapping as _response_mapping,
    sensor_value as _sensor_value,
    sensor_value_or_none as _sensor_value_or_none,
)
from oqlos.hardware.tic249_units import TIC249_DEFAULT_TARGET_VELOCITY


logger = logging.getLogger(__name__)


# ── Peripheral name mapping ──────────────────────────────────────────────────
# OQL target names → firmware peripheral IDs
_PERIPHERAL_MAP = {
    "pump": "pump-main",
    "pump-main": "pump-main",
    "pump_main": "pump-main",
    "pompa": "pump-main",
    "pompa 1": "pump-main",
    "pompa 2": "pump-main",
    "pompa-1": "pump-main",
    "pompa-2": "pump-main",
    "pompa-kalibracyjna": "pump-main",
    "pompa-testowa": "pump-main",
    "pompa-próżniowa": "pump-main",
    "pompa-ciśnieniowa": "pump-main",
    "pompa-podciśnieniowa": "pump-main",
    "compressor": "pump-main",
    "sprężarka": "pump-main",
    "valve": "valve-1",
    "valve-inlet": "valve-1",
    "valve_inlet": "valve-1",
    "valve-outlet": "valve-2",
    "valve_outlet": "valve-2",
    "zawór-izolacyjny": "valve-1",
    "zawor-izolacyjny": "valve-1",
    "zawór-wlotowy": "valve-1",
    "zawor-wlotowy": "valve-1",
    "zawór-wylotowy": "valve-2",
    "zawor-wylotowy": "valve-2",
    "nc-sensor": "nc-sensor",
    "nc_sensor": "nc-sensor",
    "pressure-sensor": "pressure-sensor",
    "pressure_sensor": "pressure-sensor",
}

for i in range(1, 15):
    _PERIPHERAL_MAP.setdefault(f"valve-{i}", f"valve-{i}")
    _PERIPHERAL_MAP.setdefault(f"valve_{i}", f"valve-{i}")
    _PERIPHERAL_MAP.setdefault(f"zawór-{i}", f"valve-{i}")
    _PERIPHERAL_MAP.setdefault(f"zawor-{i}", f"valve-{i}")

# Circuit valves (NC/SC/WC) — Polish and English names
for circuit in ("nc", "sc", "wc"):
    _PERIPHERAL_MAP[f"valve-{circuit}"] = f"valve-{circuit}"
    _PERIPHERAL_MAP[f"zawór-{circuit}"] = f"valve-{circuit}"
    _PERIPHERAL_MAP[f"zawor-{circuit}"] = f"valve-{circuit}"

# Conceptual valve names → actual firmware peripheral IDs
_PERIPHERAL_MAP["valve-overpressure"] = "valve-5"
_PERIPHERAL_MAP["zawór-overpressure"] = "valve-5"
_PERIPHERAL_MAP["zawor-overpressure"] = "valve-5"
_PERIPHERAL_MAP["overpressure"] = "valve-5"

# Bottle valve (conceptual — no direct firmware peripheral, map to valve-1)
_PERIPHERAL_MAP["zawór-butli"] = "valve-1"
_PERIPHERAL_MAP["zawor-butli"] = "valve-1"
_PERIPHERAL_MAP["valve-butli"] = "valve-1"
_PERIPHERAL_MAP["bottle-valve"] = "valve-1"

# Artificial lung
_PERIPHERAL_MAP["lung"] = "lung-main"
_PERIPHERAL_MAP["lung-main"] = "lung-main"
_PERIPHERAL_MAP["płuco"] = "lung-main"
_PERIPHERAL_MAP["pluco"] = "lung-main"
_PERIPHERAL_MAP["sztuczne_pluco"] = "lung-main"
_PERIPHERAL_MAP["sztuczne pluco"] = "lung-main"
_PERIPHERAL_MAP["sztuczne płuco"] = "lung-main"

# OQL sensor names (AI01, AI02, etc.) → firmware peripheral IDs
_SENSOR_MAP = {
    "AI01": "nc-sensor",
    "ciśnienie-nc": "nc-sensor",
    "cisnienie-nc": "nc-sensor",
    "nadciśnienie": "nc-sensor",
    "nadcisnienie": "nc-sensor",
    "AI02": "sc-sensor",
    "ciśnienie-sc": "sc-sensor",
    "cisnienie-sc": "sc-sensor",
    "AI03": "wc-sensor",
    "ciśnienie-wc": "wc-sensor",
}


class FirmwareAdapter:
    """HTTP bridge between the OQL interpreter and firmware simulator."""

    def __init__(
        self,
        base_url: str = "http://localhost:8202",
        timeout: float = 5.0,
        mock: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.mock = mock
        self.lung_motor_url = get_settings().lung_motor_url.rstrip("/")
        self._client: Any = None
        self.last_read_failures: dict[str, str] = {}

    def _get_client(self):
        if self._client is None:
            if httpx is None:
                raise FirmwareDependencyError("firmware HTTP client is unavailable")
            self._client = httpx.Client(base_url=self.base_url, timeout=self.timeout)
        return self._client

    def close(self):
        if self._client:
            self._client.close()
            self._client = None

    def _get_lung_motor_url(self) -> str:
        url = getattr(self, "lung_motor_url", "")
        if url:
            return str(url).rstrip("/")
        return get_settings().lung_motor_url.rstrip("/")

    # ── Health check ─────────────────────────────────────────────────────────

    def is_available(self) -> bool:
        """Check if firmware simulator is reachable."""
        try:
            r = self._get_client().get("/api/v1/health")
            return r.status_code == 200
        except FIRMWARE_OPERATION_ERRORS:
            return False

    # ── Peripheral control ───────────────────────────────────────────────────

    def _resolve_peripheral(self, target: str) -> str:
        """Resolve an OQL target name to a firmware peripheral ID."""
        key = target.lower().replace(" ", "-")
        return _PERIPHERAL_MAP.get(key, key)

    @staticmethod
    def _raise_if_rejected(data: Any, context: str) -> None:
        """Raise when a hardware endpoint reports logical failure in JSON."""
        if not isinstance(data, dict):
            return

        message = _extract_failure_message(data)
        if message:
            raise FirmwareRejectedError(f"{context} rejected: {message}")

    def set_peripheral(self, target: str, value: Any) -> dict:
        """Set peripheral value via firmware API.

        Routes pump commands to POST /api/v1/hardware/pump and
        valve commands to POST /api/v1/hardware/valve/{id} so that
        the HardwareGateway actually drives real hardware.
        Falls back to PUT /api/v1/peripherals/{pid} for unknown types.
        """
        pid = self._resolve_peripheral(target)

        # Route to hardware-specific endpoints for real device control
        if pid.startswith("pump"):
            power = _parse_numeric(value)
            r = self._get_client().post(
                "/api/v1/hardware/pump",
                params={"power_pct": power},
            )
            r.raise_for_status()
            data = _response_mapping(r)
            self._raise_if_rejected(data, f"{target} ({pid})")
            # Also update peripheral state for UI consistency
            self._get_client().put(
                f"/api/v1/peripherals/{pid}",
                json={"currentValue": value, "targetValue": value},
            )
            return data

        if pid.startswith("valve"):
            bool_value = bool(value) if not isinstance(value, bool) else value
            if isinstance(value, (int, float)):
                bool_value = value != 0
            r = self._get_client().post(
                f"/api/v1/hardware/valve/{pid}",
                params={"value": str(bool_value).lower()},
            )
            r.raise_for_status()
            data = _response_mapping(r)
            self._raise_if_rejected(data, f"{target} ({pid})")
            # Also update peripheral state for UI consistency
            self._get_client().put(
                f"/api/v1/peripherals/{pid}",
                json={"currentValue": value, "targetValue": value},
            )
            return data

        if pid.startswith("lung"):
            # Lung motor: value > 0 starts reciprocating, 0 stops
            lung_url = self._get_lung_motor_url()
            val_num = _parse_numeric(value)
            cycles = int(val_num) if val_num > 0 else 0
            if cycles > 0:
                payload = {
                    "steps": 500,
                    "speed": TIC249_DEFAULT_TARGET_VELOCITY,
                    "cycles": cycles,
                    "pause": 0.5,
                }
                try:
                    r = self._get_client().post(
                        "/api/v1/hardware/lung",
                        params=payload,
                    )
                    r.raise_for_status()
                    data = _response_mapping(r)
                    self._raise_if_rejected(data, f"{target} ({pid})")
                    return data
                except _HTTP_STATUS_ERRORS as exc:
                    if exc.response.status_code != 404:
                        raise
                direct = httpx.Client(base_url=lung_url, timeout=self.timeout)
                try:
                    r = direct.post("/api/reciprocate", json=payload)
                    r.raise_for_status()
                    data = _response_mapping(r)
                    self._raise_if_rejected(data, f"{target} ({pid})")
                    return data
                finally:
                    direct.close()

            try:
                r = self._get_client().post("/api/v1/hardware/lung/stop")
                r.raise_for_status()
                data = _response_mapping(r)
                self._raise_if_rejected(data, f"{target} ({pid})")
                # The OqlOS lung endpoint applies the canonical
                # deenergizeOnStop policy in PluginHardwareGateway.  A second
                # direct request here would bypass that policy and previously
                # referenced an uninitialised fallback client.
                return data
            except _HTTP_STATUS_ERRORS as exc:
                if exc.response.status_code != 404:
                    raise

            direct = httpx.Client(base_url=lung_url, timeout=self.timeout)
            try:
                r = direct.post("/api/stop")
                r.raise_for_status()
                data = _response_mapping(r)
                self._raise_if_rejected(data, f"{target} ({pid})")
                deenergize = direct.post("/api/energize", json={"enable": False})
                deenergize.raise_for_status()
                self._raise_if_rejected(
                    _response_mapping(deenergize),
                    f"{target} ({pid}) deenergize",
                )
                return data
            finally:
                direct.close()

        # Fallback: generic peripheral update (state only)
        r = self._get_client().put(
            f"/api/v1/peripherals/{pid}",
            json={"currentValue": value, "targetValue": value},
        )
        r.raise_for_status()
        data = _response_mapping(r)
        self._raise_if_rejected(data, f"{target} ({pid})")
        return data

    def pump_off(self, target: str = "pump") -> dict:
        return self.set_peripheral(target, 0)

    def pump_set(self, target: str, value: float) -> dict:
        return self.set_peripheral(target, value)

    def valve_open(self, target: str = "valve") -> dict:
        return self.set_peripheral(target, 1)

    def valve_close(self, target: str = "valve") -> dict:
        return self.set_peripheral(target, 0)

    def reset_peripherals(self) -> dict:
        r = self._get_client().post("/api/v1/peripherals/reset")
        r.raise_for_status()
        return _response_mapping(r)

    # ── Sensor reading ───────────────────────────────────────────────────────

    def read_state(self) -> dict:
        """Read full firmware state."""
        r = self._get_client().get("/api/v1/state")
        r.raise_for_status()
        return _response_mapping(r)

    def read_sensor(self, sensor_name: str) -> float:
        """Read a sensor value by OQL name (AI01, AI02, etc.).

        Raises :class:`FirmwareAdapterError` when the sensor cannot be read.
        Returning ``0.0`` made an unreachable channel look like a real zero
        reading, so a threshold could be evaluated on a value that never came
        from the hardware.
        """
        pid = _SENSOR_MAP.get(sensor_name, sensor_name.lower())
        try:
            r = self._get_client().get(f"/api/v1/hardware/sensor/{pid}")
            r.raise_for_status()
            return _sensor_value(_response_mapping(r), "value")
        except FIRMWARE_OPERATION_ERRORS:
            # Fallback to state endpoint
            state = self.read_state()
            peripherals = state.get("peripherals", state)
            if isinstance(peripherals, dict):
                p = peripherals.get(pid, {})
                if isinstance(p, dict):
                    value = _sensor_value_or_none(p, "currentValue")
                    if value is not None:
                        return value
        raise FirmwareAdapterError(f"sensor '{sensor_name}' is unreadable")

    def read_all_sensors(self) -> dict[str, float]:
        """Read all known sensor values.

        Several alias keys address the same peripheral (``_SENSOR_MAP`` has five
        names for ``nc-sensor``), so each peripheral is read once and the value
        is shared. A poll used to issue ten HTTP requests for three channels,
        which is slow enough to miss a short ``WAIT_UNTIL`` interval.
        """
        result: dict[str, float] = {}
        values_by_peripheral: dict[str, float] = {}
        failed_peripherals: dict[str, str] = {}
        self.last_read_failures = {}
        for cql_name, pid in _SENSOR_MAP.items():
            if pid not in values_by_peripheral and pid not in failed_peripherals:
                try:
                    r = self._get_client().get(f"/api/v1/hardware/sensor/{pid}")
                    r.raise_for_status()
                    values_by_peripheral[pid] = _sensor_value(_response_mapping(r), "value")
                except FIRMWARE_OPERATION_ERRORS as exc:
                    failed_peripherals[pid] = f"{type(exc).__name__}: {exc}"
                    values_by_peripheral[pid] = 0.0
            if pid in failed_peripherals:
                # The 0.0 keeps the historical return contract, but it must be
                # distinguishable from a real zero reading: the interpreter
                # uses this map to drop the value from its cache.
                self.last_read_failures[cql_name] = failed_peripherals[pid]
            result[cql_name] = values_by_peripheral[pid]
        return result

    def expand_sensor_aliases(self, readings: dict[str, float]) -> dict[str, float]:
        """Repeat each reading under every alias of the same ADC channel.

        One physical input is addressed as ``AI01``, ``ai01``, ``PI1`` or
        ``v1`` depending on the consumer. The interpreter cache must expose
        all of them so ``WAIT_UNTIL 'PI1'`` refreshes when ``AI01`` does.
        """
        from oqlos.hardware.client.adc import adc_sensor_aliases

        expanded: dict[str, float] = {}
        for name, value in readings.items():
            for alias in adc_sensor_aliases(name):
                expanded[alias] = value
        return expanded

    # ── OQL action keywords ─────────────────────────────────────────────────

    _ACTION_KEYWORDS = {
        "off",
        "on",
        "set",
        "open",
        "close",
        "start",
        "stop",
        "reset",
        "read",
        "confirm",
        "potwierdź",
        "potwierdz",
        "wyłącz",
        "wylacz",
        "włącz",
        "wlacz",
        "ustaw",
        "otwórz",
        "otworz",
        "zamknij",
        "zmierz",
        "sprawdź",
        "sprawdz",
        "odczytaj",
        "wyzeruj",
    }

    # ── OQL action dispatch ──────────────────────────────────────────────────

    def _resolve_dispatch_target(
        self, target: str, method: str, args: str
    ) -> tuple[str, str, str]:
        """Resolve peripheral_id, effective method, and remaining args.

        When 'method' isn't an action keyword (e.g. Valve.6), combine
        target-method into a peripheral identifier and promote args.
        """
        import re as _re

        method_lower = method.lower().strip()
        target_lower = target.lower().strip()
        args_stripped = args.strip()

        if method_lower not in self._ACTION_KEYWORDS or _re.match(
            r"^\d+$", method_lower
        ):
            combined = f"{target_lower}-{method_lower}"
            self._resolve_peripheral(combined)
            return combined, args_stripped.lower() if args_stripped else "on", ""

        return target_lower, method_lower, args_stripped

    # ── Action Handlers ──────────────────────────────────────────────────────

    def _handle_lung_action(
        self, target: str, peripheral: str, method: str, args: str
    ) -> dict:
        if method in {"off", "stop", "wyłącz", "wylacz", "zamknij", "close"}:
            data = self.set_peripheral(peripheral, 0)
            return {"ok": True, "detail": f"{target}.stop → lung stopped", "data": data}
        cycles = _parse_numeric(args) if args.strip() else 5
        data = self.set_peripheral(peripheral, cycles)
        return {
            "ok": True,
            "detail": f"{target}.reciprocate → {int(cycles)} cycles",
            "data": data,
        }

    def _handle_valve_action(
        self, target: str, peripheral: str, method: str, args: str
    ) -> dict:
        if method in {"off", "wyłącz", "wylacz", "stop", "zamknij", "close"}:
            data = self.valve_close(peripheral)
            return {"ok": True, "detail": f"{target}.close → 0", "data": data}
        if method in {"open", "otwórz", "otworz"}:
            data = self.valve_open(peripheral)
            return {"ok": True, "detail": f"{target}.open → 1", "data": data}
        # default to open/on
        data = self.valve_open(peripheral)
        return {"ok": True, "detail": f"{target}.open (default) → 1", "data": data}

    def _handle_pump_action(
        self, target: str, peripheral: str, method: str, args: str
    ) -> dict:
        if method in {"off", "wyłącz", "wylacz", "stop"}:
            data = self.pump_off(peripheral)
            return {"ok": True, "detail": f"{target}.off → 0", "data": data}
        val = _parse_numeric(args) if args.strip() else 1.0
        data = self.pump_set(peripheral, val)
        return {"ok": True, "detail": f"{target}.set → {val}", "data": data}

    def _handle_common_action(self, target: str, method: str, args: str) -> dict | None:
        if method in {"reset", "wyzeruj"}:
            data = self.reset_peripherals()
            return {"ok": True, "detail": "reset all", "data": data}
        if method in {"confirm", "potwierdź", "potwierdz"}:
            return {"ok": True, "detail": f"Operator confirmed: {args}", "data": {}}
        return None

    def _execute_method(
        self, target: str, peripheral_target: str, method_lower: str, args: str
    ) -> dict:
        """Execute the resolved method on the target peripheral using a dispatch table."""
        common = self._handle_common_action(target, method_lower, args)
        if common:
            return common

        pid = self._resolve_peripheral(peripheral_target)

        # Sensor reading
        if method_lower in {"read", "zmierz", "sprawdź", "sprawdz", "odczytaj"}:
            try:
                val = self.read_sensor(peripheral_target)
            except FIRMWARE_OPERATION_ERRORS:
                failure = _firmware_failure("sensor_unreadable")
                failure["sensor"] = str(target)
                return failure
            return {"ok": True, "detail": f"{target} = {val}", "data": {"value": val}}

        # Type-specific dispatch
        if pid.startswith("lung"):
            return self._handle_lung_action(target, pid, method_lower, args)
        if pid.startswith("valve"):
            return self._handle_valve_action(target, pid, method_lower, args)
        if pid.startswith("pump"):
            return self._handle_pump_action(target, pid, method_lower, args)

        # Fallback for generic peripherals
        val = _parse_numeric(args) if args.strip() else 1
        data = self.set_peripheral(pid, val)
        return {"ok": True, "detail": f"{target}.{method_lower} → {val}", "data": data}

    def dispatch_action(self, target: str, method: str, args: str = "") -> dict:
        """Dispatch an OQL action (→ Target.method args) to firmware.

        Handles patterns like:
          → Pump.off           target=Pump, method=off
          → Valve.6 on         target=Valve, method=6 → reinterpreted as target=valve-6, method=on
          → BO06.on            target=BO06, method=on

        Returns:
            {"ok": True/False, "detail": str, "data": any}
        """
        peripheral_target, effective_method, remaining_args = (
            self._resolve_dispatch_target(target, method, args)
        )

        try:
            return self._execute_method(
                target, peripheral_target, effective_method, remaining_args or args
            )
        except FIRMWARE_OPERATION_ERRORS as exc:
            logger.warning(
                "Firmware command failed exception_type=%s",
                type(exc).__name__,
            )
            return _firmware_failure("firmware-command-unavailable")
