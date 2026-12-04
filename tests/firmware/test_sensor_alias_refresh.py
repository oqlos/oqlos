"""A fresh reading must be visible under every alias of the same ADC channel.

Regression guard for ticket-005 follow-up: scenarios wait on ``PI1`` while the
firmware refresh publishes ``AI01``; without alias expansion the wait polls a
value that never changes and every run reports the same number.
"""

from __future__ import annotations

import pytest

from oqlos.core._firmware_executor import FirmwareExecutor
from oqlos.hardware.client.adc import adc_sensor_aliases


class FakeFirmware:
    """Firmware stand-in that returns the same readings as the real adapter."""

    def __init__(self, values: dict[str, float], failures: dict[str, str] | None = None):
        self.values = values
        self.last_read_failures = dict(failures or {})

    def read_all_sensors(self) -> dict[str, float]:
        return dict(self.values)

    def expand_sensor_aliases(self, readings: dict[str, float]) -> dict[str, float]:
        expanded: dict[str, float] = {}
        for name, value in readings.items():
            for alias in adc_sensor_aliases(name):
                expanded[alias] = value
        return expanded


class RecordingOutput:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warn(self, message: str) -> None:
        self.warnings.append(message)


def _executor(firmware, output=None) -> FirmwareExecutor:
    executor = FirmwareExecutor(
        mode="execute",
        use_plugin_gateway=False,
        output_handler=output,
    )
    executor._firmware = firmware
    return executor


def test_alias_set_covers_every_spelling_of_one_channel() -> None:
    aliases = adc_sensor_aliases("AI01")
    assert {"AI01", "ai01", "PI1", "pi1", "v1", "V1"} <= aliases
    assert "AI02" not in aliases
    assert adc_sensor_aliases("cisnienie-nc") >= {"ai01", "PI1"}
    assert adc_sensor_aliases("pi1.min") == adc_sensor_aliases("AI01")


def test_refresh_publishes_the_reading_under_the_scenario_alias() -> None:
    cache: dict[str, float] = {}
    _executor(FakeFirmware({"AI01": 5.5998})).refresh_sensors_from_firmware(cache)

    assert cache["AI01"] == pytest.approx(5.5998)
    assert cache["PI1"] == pytest.approx(5.5998)


def test_polled_alias_moves_when_the_hardware_changes() -> None:
    firmware = FakeFirmware({"AI01": 5.5998})
    executor = _executor(firmware)
    cache: dict[str, float] = {}

    executor.refresh_sensors_from_firmware(cache)
    first = cache["PI1"]

    firmware.values["AI01"] = -9.4
    executor.refresh_sensors_from_firmware(cache)

    assert cache["PI1"] == pytest.approx(-9.4)
    assert cache["PI1"] != first


def test_observation_hook_stays_canonical() -> None:
    observed: list[dict[str, float]] = []
    executor = FirmwareExecutor(
        mode="execute",
        use_plugin_gateway=False,
        on_sensors_observed=observed.append,
    )
    executor._firmware = FakeFirmware({"AI01": 1.0})
    cache: dict[str, float] = {}

    executor.refresh_sensors_from_firmware(cache)

    assert observed == [{"AI01": 1.0}]
    assert "PI1" in cache


def test_refresh_failure_is_reported_once_and_keeps_the_last_value() -> None:
    output = RecordingOutput()

    class BrokenFirmware:
        def read_all_sensors(self) -> dict[str, float]:
            raise RuntimeError("StackNet unreachable")

    executor = _executor(BrokenFirmware(), output)
    cache = {"PI1": 5.6}

    executor.refresh_sensors_from_firmware(cache)
    executor.refresh_sensors_from_firmware(cache)

    assert cache["PI1"] == 5.6
    assert len(output.warnings) == 1
    assert "StackNet unreachable" in output.warnings[0]


def test_firmware_without_alias_support_still_refreshes() -> None:
    """Older adapters only implement read_all_sensors; they must keep working."""

    class LegacyFirmware:
        def read_all_sensors(self) -> dict[str, float]:
            return {"AI01": 1.25}

    executor = FirmwareExecutor(mode="execute", use_plugin_gateway=False)
    executor._firmware = LegacyFirmware()
    cache: dict[str, float] = {}

    executor.refresh_sensors_from_firmware(cache)

    assert cache == {"AI01": 1.25}


def test_failed_peripheral_is_not_cached_as_a_zero_reading() -> None:
    """A missing sensor must look missing, not like a real 0 mbar."""
    firmware = FakeFirmware(
        {"AI01": 0.0, "AI02": 0.25},
        failures={"AI01": "ConnectError: StackNet unreachable"},
    )
    executor = _executor(firmware)
    cache = {"PI1": 5.6, "AI01": 5.6, "AI02": 0.1}

    executor.refresh_sensors_from_firmware(cache)

    # The failing channel and all of its aliases are gone; the healthy one moved.
    assert "PI1" not in cache
    assert "AI01" not in cache
    assert cache["AI02"] == pytest.approx(0.25)


def test_failed_peripheral_is_not_reported_as_a_telemetry_reading() -> None:
    observed: list[dict[str, float]] = []
    executor = FirmwareExecutor(
        mode="execute",
        use_plugin_gateway=False,
        on_sensors_observed=observed.append,
    )
    executor._firmware = FakeFirmware(
        {"AI01": 0.0, "AI02": 0.25},
        failures={"AI01": "ConnectError: StackNet unreachable"},
    )

    executor.refresh_sensors_from_firmware({})

    assert observed == [{"AI02": 0.25}]
