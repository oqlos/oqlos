"""An unreadable sensor must be an error, not a fabricated zero.

`read_sensor()` used to return `0.0` when both the sensor endpoint and the state
fallback failed, and the `read`/`measure` action reported `ok: true` with that
number. A threshold could then be evaluated on a value that never came from the
hardware.
"""

from __future__ import annotations

import httpx
import pytest

from oqlos.hardware.firmware_adapter import FirmwareAdapter
from oqlos.hardware.firmware_adapter_boundary import FirmwareAdapterError


class _Response:
    def __init__(self, payload: object):
        self.payload = payload
        self.status_code = 200

    def json(self) -> object:
        return self.payload

    def raise_for_status(self) -> None:
        return None


def _adapter(client: object) -> FirmwareAdapter:
    adapter = FirmwareAdapter.__new__(FirmwareAdapter)
    adapter.base_url = "http://localhost:8202"
    adapter.timeout = 5.0
    adapter.mock = False
    adapter.lung_motor_url = "http://localhost:8205"
    adapter._client = client
    adapter.last_read_failures = {}
    return adapter


def test_read_sensor_raises_when_both_paths_fail() -> None:
    class Client:
        def get(self, path: str) -> _Response:
            if path.endswith("/state"):
                return _Response({"peripherals": {}})
            raise httpx.ConnectError("StackNet unreachable")

    with pytest.raises(FirmwareAdapterError, match="unreadable"):
        _adapter(Client()).read_sensor("AI01")


def test_read_sensor_keeps_the_state_fallback_value() -> None:
    class Client:
        def get(self, path: str) -> _Response:
            if path.endswith("/state"):
                return _Response({"peripherals": {"nc-sensor": {"currentValue": 2.5}}})
            raise httpx.ConnectError("StackNet unreachable")

    assert _adapter(Client()).read_sensor("AI01") == pytest.approx(2.5)


def test_state_fallback_without_a_reading_is_still_an_error() -> None:
    """A state entry that carries no value must not become 0.0."""

    class Client:
        def get(self, path: str) -> _Response:
            if path.endswith("/state"):
                return _Response({"peripherals": {"nc-sensor": {"state": "idle"}}})
            raise httpx.ConnectError("StackNet unreachable")

    with pytest.raises(FirmwareAdapterError):
        _adapter(Client()).read_sensor("AI01")


def test_measure_action_reports_failure_instead_of_zero() -> None:
    class Client:
        def get(self, path: str) -> _Response:
            if path.endswith("/state"):
                return _Response({"peripherals": {}})
            raise httpx.ConnectError("StackNet unreachable")

    adapter = _adapter(Client())
    result = adapter._execute_method("PI1", "nc-sensor", "read", "")

    assert result["ok"] is False
    assert result["error_code"] == "C2004-HW-0012"
    assert result["issue_code"] == "sensor_unreadable"
    assert result["sensor"] == "PI1"
    assert "value" not in result.get("data", {})
