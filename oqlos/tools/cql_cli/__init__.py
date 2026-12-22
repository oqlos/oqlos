"""Backward-compatible module path for the modular OQL CLI."""

from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
  "OqlInterpreter": ("oqlos.core.interpreter", "OqlInterpreter"),
  "CqlInterpreter": ("oqlos.core.interpreter", "OqlInterpreter"),
  "check_firmware_health": ("oqlos.tools.hardware_diagnose.health", "check_firmware_health"),
  "check_firmware_identify": ("oqlos.tools.hardware_diagnose.health", "check_firmware_identify"),
  "_commands_module": (f"{__name__}.commands", None),
  "_main_module": (f"{__name__}.main", None),
  "_preflight_module": (f"{__name__}.preflight", None),
  "DEFAULT_FIRMWARE_URL": (f"{__name__}.commands", "DEFAULT_FIRMWARE_URL"),
  "default_firmware_url": (f"{__name__}.commands", "default_firmware_url"),
  "_run_single_command": (f"{__name__}.commands", "run_single_command"),
  "_run_source": (f"{__name__}.commands", "run_source"),
  "_ensure_firmware_running": (f"{__name__}.preflight", "ensure_firmware_running"),
  "_preflight_hardware": (f"{__name__}.preflight", "preflight_hardware"),
  "_result_payload": (f"{__name__}.utils", "build_result_payload"),
  "_build_single_command_scenario": (f"{__name__}.utils", "build_single_command_scenario"),
  "_normalize_target_name": (f"{__name__}.utils", "normalize_target_name"),
  "_output_yaml": (f"{__name__}.utils", "output_yaml"),
  "_parse_sensor_overrides": (f"{__name__}.utils", "parse_sensor_overrides"),
  "_resolve_required_adapter": (f"{__name__}.utils", "resolve_required_adapter"),
  "_validate_directory": (f"{__name__}.utils", "validate_directory"),
}


def _import_module_preserving_main(module_name: str) -> Any:
  entry = globals().get("main")
  module = importlib.import_module(module_name)
  if module_name == f"{__name__}.main" and callable(entry):
    globals()["main"] = entry
  return module


def __getattr__(name: str) -> Any:
  target = _LAZY_EXPORTS.get(name)
  if target is None:
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
  module_name, attr_name = target
  module = _import_module_preserving_main(module_name)
  return module if attr_name is None else getattr(module, attr_name)


def __dir__() -> list[str]:
  return sorted(set(globals()) | set(__all__))


def _sync_compat_symbols() -> dict[tuple[object, str], object]:
  """Inject legacy monkeypatch hooks for one CLI invocation only."""
  globs = globals()
  preflight_module = __getattr__("_preflight_module")
  commands_module = __getattr__("_commands_module")
  main_module = __getattr__("_main_module")

  overrides: dict[tuple[object, str], object] = {}
  preflight_map = (
    ("check_firmware_health", "check_firmware_health"),
    ("check_firmware_identify", "check_firmware_identify"),
    ("_ensure_firmware_running", "ensure_firmware_running"),
    ("_preflight_hardware", "preflight_hardware"),
  )
  for local_name, target_attr in preflight_map:
    if local_name in globs:
      if target_attr in ("check_firmware_health", "check_firmware_identify", "ensure_firmware_running"):
        overrides[(preflight_module, target_attr)] = globs[local_name]
      if local_name == "_preflight_hardware":
        overrides[(main_module, "preflight_hardware")] = globs[local_name]
  if "check_firmware_identify" in globs:
    overrides[(commands_module, "check_firmware_identify")] = globs["check_firmware_identify"]
  if "_run_single_command" in globs:
    overrides[(main_module, "run_single_command")] = globs["_run_single_command"]
  if "_validate_directory" in globs:
    overrides[(main_module, "validate_directory")] = globs["_validate_directory"]
  if "CqlInterpreter" in globs or "OqlInterpreter" in globs:
    interpreter = globs.get("CqlInterpreter", globs.get("OqlInterpreter"))
    overrides[(commands_module, "OqlInterpreter")] = interpreter
    overrides[(main_module, "OqlInterpreter")] = interpreter

  originals: dict[tuple[object, str], object] = {}
  for (module, attr), value in overrides.items():
    originals[(module, attr)] = getattr(module, attr)
    setattr(module, attr, value)
  return originals


def _restore_compat_symbols(originals: dict[tuple[object, str], object]) -> None:
  for (module, name), value in originals.items():
    setattr(module, name, value)


def main() -> None:
  main_module = __getattr__("_main_module")
  originals = _sync_compat_symbols()
  try:
    main_module.main()
  finally:
    _restore_compat_symbols(originals)


__all__ = [
  "main",
  "OqlInterpreter",
  "CqlInterpreter",
  "DEFAULT_FIRMWARE_URL",
  "default_firmware_url",
  "check_firmware_health",
  "check_firmware_identify",
  "_build_single_command_scenario",
  "_ensure_firmware_running",
  "_normalize_target_name",
  "_output_yaml",
  "_parse_sensor_overrides",
  "_preflight_hardware",
  "_resolve_required_adapter",
  "_result_payload",
  "_run_single_command",
  "_run_source",
  "_validate_directory",
]
