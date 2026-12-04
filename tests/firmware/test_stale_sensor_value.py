"""A stale cached reading must never satisfy WAIT_UNTIL on real hardware.

Regression guard for the displaynet failure: when the firmware read failed, the
interpreter kept the previous value and ``WAIT_UNTIL 'PI1'`` could pass (or fail)
on a number that had not been read from the sensor at all.
"""

from __future__ import annotations

from oqlos.core.interpreter import OqlInterpreter


class BrokenFirmware:
    """Every read fails, exactly like an unreachable controller."""

    def read_all_sensors(self) -> dict[str, float]:
        raise RuntimeError("StackNet unreachable")


def _execute_interpreter(sensor_values: dict[str, float]) -> OqlInterpreter:
    interpreter = OqlInterpreter(
        mode="execute",
        quiet=True,
        sensor_values=dict(sensor_values),
        firmware_url="http://127.0.0.1:9",
    )
    interpreter._fw_exec._firmware = BrokenFirmware()
    return interpreter


def test_wait_until_does_not_pass_on_a_stale_value() -> None:
    source = """VERSION: 6
TASK:
  NAME 'vacuum'
  WAIT_UNTIL 'PI1' '4.0 mbar' .. '6.0 mbar' EVERY '50 ms' TIMEOUT '0.2 s'
"""
    # The cache holds a value inside the range, but no read reaches the sensor.
    interpreter = _execute_interpreter({"PI1": 5.0})

    result = interpreter.run(source)

    assert result.ok is False
    assert any("WAIT_UNTIL timeout" in error for error in result.errors)
    assert any("firmware read failed" in error for error in result.errors)


def test_wait_until_passes_on_a_fresh_value() -> None:
    class LiveFirmware:
        def read_all_sensors(self) -> dict[str, float]:
            return {"AI01": 5.0}

        def expand_sensor_aliases(self, readings: dict[str, float]) -> dict[str, float]:
            return {"PI1": next(iter(readings.values()))}

    source = """VERSION: 6
TASK:
  NAME 'vacuum'
  WAIT_UNTIL 'PI1' '4.0 mbar' .. '6.0 mbar' EVERY '50 ms' TIMEOUT '0.5 s'
"""
    interpreter = _execute_interpreter({})
    interpreter._fw_exec._firmware = LiveFirmware()

    result = interpreter.run(source)

    assert result.ok is True, result.errors
