"""Direct Modbus RTU probe utility used outside the running OqlOS gateway."""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

run_probe_matrix: Any = None


def _load_run_probe_matrix():
    if run_probe_matrix is not None:
        return run_probe_matrix
    try:
        from pimodbus.discovery import run_probe_matrix as _run_probe_matrix
    except ModuleNotFoundError:
        from oqlos.hardware.discovery import _ensure_local_pimodbus_on_path

        _ensure_local_pimodbus_on_path()
        try:
            from pimodbus.discovery import run_probe_matrix as _run_probe_matrix
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "Direct Modbus RTU probing requires optional package 'pimodbus', "
                "which is not installed in this environment."
            ) from exc
    return _run_probe_matrix


READ_METHODS = {
    "read_coils": "read_coils",
    "coils": "read_coils",
    "read_discrete_inputs": "read_discrete_inputs",
    "discrete_inputs": "read_discrete_inputs",
    "read_holding_registers": "read_holding_registers",
    "holding_registers": "read_holding_registers",
    "read_input_registers": "read_input_registers",
    "input_registers": "read_input_registers",
}


def _env_typed(name: str, default, cast):
    value = os.environ.get(name)
    return cast(value) if value else default


def _env_int(name: str, default: int) -> int:
    return _env_typed(name, default, int)


def _env_int_list(name: str, fallback: list[int]) -> list[int]:
    value = os.environ.get(name)
    if not value:
        return fallback
    result: list[int] = []
    for item in value.split(","):
        item = item.strip()
        if item:
            result.append(int(item))
    return result or fallback


def _env_count_list(name: str, fallback: list[int]) -> list[int]:
    result = _env_int_list(name, fallback)
    return [max(1, item) for item in result]


def _env_str_list(name: str, fallback: list[str]) -> list[str]:
    value = os.environ.get(name)
    if not value:
        return fallback
    result = _split_values(value)
    return result or fallback


def _env_float(name: str, default: float) -> float:
    return _env_typed(name, default, float)


def _split_values(values: str | list[str]) -> list[str]:
    if isinstance(values, str):
        values = [values]
    result: list[str] = []
    for value in values:
        result.extend(item.strip() for item in value.split(",") if item.strip())
    return result


def _arg_str_list(values: list[str] | None, fallback: list[str]) -> list[str]:
    return _split_values(values) if values else fallback


def _arg_int_list(values: list[str] | None, fallback: list[int]) -> list[int]:
    return [int(item) for item in _split_values(values)] if values else fallback


def _arg_count_list(values: list[str] | None, fallback: list[int]) -> list[int]:
    return [max(1, item) for item in _arg_int_list(values, fallback)] if values else fallback


def _serials_from_env() -> list[str]:
    return [
        item.strip()
        for item in os.environ.get("MODBUS_SERIAL", "/dev/ttyACM1").split(",")
        if item.strip()
    ]


def add_modbus_probe_arguments(parser: argparse.ArgumentParser) -> None:
    """Add direct probe arguments to an argparse parser."""
    parser.add_argument("--serial", "--serials", dest="serials", action="append",
                        help="Serial port(s), comma-separated or repeated")
    parser.add_argument("--baud", "--bauds", dest="baudrates", action="append",
                        help="Baudrate(s), comma-separated or repeated")
    parser.add_argument("--parity", "--parities", dest="parities", action="append",
                        help="Parity value(s), usually N/E/O")
    parser.add_argument("--device-id", "--device-ids", dest="device_ids", action="append",
                        help="Modbus device id(s), comma-separated or repeated")
    parser.add_argument("--function", "--functions", dest="functions", action="append",
                        help="Read function(s), e.g. read_coils or holding_registers")
    parser.add_argument("--address", "--addresses", dest="addresses", action="append",
                        help="Start address(es), comma-separated or repeated")
    parser.add_argument("--count", "--counts", dest="counts", action="append",
                        help="Register/coil count(s), comma-separated or repeated")
    parser.add_argument("--timeout", type=float, default=None,
                        help="Per-attempt timeout in seconds")


def probe_options_from_args(args: argparse.Namespace) -> dict[str, Any]:
    """Build probe options from CLI args, falling back to the legacy MODBUS_* env."""
    return {
        "serials": _arg_str_list(getattr(args, "serials", None), _serials_from_env()),
        "baudrates": _arg_int_list(
            getattr(args, "baudrates", None),
            _env_int_list("MODBUS_BAUDS", [_env_int("MODBUS_BAUD", 4800)]),
        ),
        "parities": _arg_str_list(
            getattr(args, "parities", None),
            _env_str_list("MODBUS_PARITIES", [os.environ.get("MODBUS_PARITY", "N")]),
        ),
        "device_ids": _arg_int_list(
            getattr(args, "device_ids", None),
            _env_int_list("MODBUS_DEVICE_IDS", [_env_int("MODBUS_DEVICE_ID", 1)]),
        ),
        "functions": _arg_str_list(
            getattr(args, "functions", None),
            _env_str_list("MODBUS_FUNCTIONS", ["read_coils"]),
        ),
        "addresses": _arg_int_list(
            getattr(args, "addresses", None),
            _env_int_list("MODBUS_ADDRESSES", [0]),
        ),
        "counts": _arg_count_list(
            getattr(args, "counts", None),
            _env_count_list("MODBUS_COUNTS", [_env_int("MODBUS_COUNT", 1)]),
        ),
        "timeout": (
            args.timeout
            if getattr(args, "timeout", None) is not None
            else _env_float("MODBUS_PROBE_TIMEOUT", 0.5)
        ),
    }


def run_modbus_probe_from_args(args: argparse.Namespace) -> dict[str, Any]:
    """Run the direct Modbus probe using CLI args with env fallback."""
    return run_modbus_probe(**probe_options_from_args(args))


def run_modbus_probe_from_env() -> dict[str, Any]:
    """Run the direct Modbus probe using the legacy MODBUS_* environment contract."""
    return run_modbus_probe(
        serials=_serials_from_env(),
        baudrates=_env_int_list("MODBUS_BAUDS", [_env_int("MODBUS_BAUD", 4800)]),
        parities=_env_str_list("MODBUS_PARITIES", [os.environ.get("MODBUS_PARITY", "N")]),
        device_ids=_env_int_list("MODBUS_DEVICE_IDS", [_env_int("MODBUS_DEVICE_ID", 1)]),
        functions=_env_str_list("MODBUS_FUNCTIONS", ["read_coils"]),
        addresses=_env_int_list("MODBUS_ADDRESSES", [0]),
        counts=_env_count_list("MODBUS_COUNTS", [_env_int("MODBUS_COUNT", 1)]),
        timeout=_env_float("MODBUS_PROBE_TIMEOUT", 0.5),
    )


def run_modbus_probe(
    *,
    serials: list[str],
    baudrates: list[int],
    parities: list[str],
    device_ids: list[int],
    functions: list[str],
    addresses: list[int],
    counts: list[int],
    timeout: float,
) -> dict[str, Any]:
    """Try all requested Modbus RTU read combinations and return JSON-safe results."""
    return _load_run_probe_matrix()(
        serials=serials,
        baudrates=baudrates,
        parities=parities,
        device_ids=device_ids,
        functions=functions,
        addresses=addresses,
        counts=counts,
        timeout=timeout,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Modbus RTU directly outside OqlOS runtime")
    add_modbus_probe_arguments(parser)
    args = parser.parse_args(argv)

    result = run_modbus_probe_from_args(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
