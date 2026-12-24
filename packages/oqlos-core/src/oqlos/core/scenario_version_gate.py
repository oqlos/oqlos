"""Unified scenario version parser selection gate for importer/exporter validation (OQ-00)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .oql_versioning import (
    OQL_VERSION_V4,
    OQL_VERSION_V5,
    OQL_VERSION_CURRENT,
    OQL_VERSION_LEGACY,
    is_supported_oql_version,
    resolve_oql_version,
)

SCHEMA = "oqlos.scenario-version-gate/v1"


def select_scenario_parser(
    source_text: str,
    *,
    available_parsers: Mapping[int, str],
) -> dict[str, Any]:
    """Explicitly select the parser matching a scenario's declared version.

    Never allows ``PASS`` when the version is unknown or the matching parser is unavailable.
    """
    if not isinstance(source_text, str) or not source_text.strip():
        raise ValueError("source_text must be a non-empty string")
    info = resolve_oql_version(source_text)
    version = info.effective
    if info.declared is not None and not is_supported_oql_version(info.declared):
        return {
            "schema": SCHEMA,
            "declared_version": info.declared,
            "effective_version": version,
            "selected_parser": None,
            "status": "unknown_version",
            "pass_allowed": False,
            "reason": f"unsupported declared OQL version: {info.declared}",
        }
    parser_name = available_parsers.get(version)
    if not parser_name:
        return {
            "schema": SCHEMA,
            "declared_version": info.declared,
            "effective_version": version,
            "selected_parser": None,
            "status": "parser_unavailable",
            "pass_allowed": False,
            "reason": f"no parser registered for OQL version {version}",
        }
    return {
        "schema": SCHEMA,
        "declared_version": info.declared,
        "effective_version": version,
        "selected_parser": parser_name,
        "status": "parser_selected",
        "pass_allowed": True,
        "reason": None,
    }


__all__ = [
    "OQL_VERSION_LEGACY",
    "OQL_VERSION_V4",
    "OQL_VERSION_V5",
    "OQL_VERSION_CURRENT",
    "SCHEMA",
    "select_scenario_parser",
]
