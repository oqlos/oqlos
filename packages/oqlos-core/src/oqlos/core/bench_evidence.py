"""Link bench test evidence records to deployments with PASS/FAIL receipts (OQ-01).

Preserves scenario version, timezone-aware timestamp, unit, and environment type,
and strictly separates physical measurements from simulation or dry-run outputs.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from .oql_versioning import is_supported_oql_version

BENCH_EVIDENCE_SCHEMA = "oqlos.bench-evidence/v1"
DEPLOYMENT_EVIDENCE_LINK_SCHEMA = "oqlos.deployment-bench-link/v1"
VALID_VERDICTS: tuple[str, ...] = ("PASS", "FAIL")
MEASUREMENT_ENV_TYPES: tuple[str, ...] = ("hardware_bench", "hil")
SIMULATION_ENV_TYPES: tuple[str, ...] = ("simulation", "dry_run")
VALID_ENV_TYPES: tuple[str, ...] = MEASUREMENT_ENV_TYPES + SIMULATION_ENV_TYPES


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _normalize_timestamp(value: Any) -> str:
    raw = _require_non_empty_str(value, "recorded_at")
    candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(f"recorded_at must be an ISO-8601 timestamp: {raw!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("recorded_at must include timezone offset or trailing 'Z'")
    return raw


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_bench_evidence_record(
    *,
    test_id: str,
    deployment_id: str,
    verdict: str,
    scenario_version: int,
    recorded_at: str,
    unit: str,
    environment_type: str,
    value: int | float,
    source_receipt_ref: str,
    notes: str | None = None,
) -> dict[str, Any]:
    """Validate and normalize one bench test evidence record linked to a deployment."""
    clean_test_id = _require_non_empty_str(test_id, "test_id")
    clean_deployment_id = _require_non_empty_str(deployment_id, "deployment_id")
    clean_receipt_ref = _require_non_empty_str(source_receipt_ref, "source_receipt_ref")
    clean_unit = _require_non_empty_str(unit, "unit")
    clean_recorded_at = _normalize_timestamp(recorded_at)

    if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
        raise ValueError(f"verdict must be one of {VALID_VERDICTS}, got {verdict!r}")
    if isinstance(scenario_version, bool) or not isinstance(scenario_version, int) or not is_supported_oql_version(scenario_version):
        raise ValueError(f"unsupported scenario_version: {scenario_version!r}")
    if not isinstance(environment_type, str) or environment_type not in VALID_ENV_TYPES:
        raise ValueError(f"environment_type must be one of {VALID_ENV_TYPES}, got {environment_type!r}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"value must be a finite number, got {value!r}")

    is_measurement = environment_type in MEASUREMENT_ENV_TYPES
    body: dict[str, Any] = {
        "schema": BENCH_EVIDENCE_SCHEMA,
        "test_id": clean_test_id,
        "deployment_id": clean_deployment_id,
        "verdict": verdict,
        "scenario_version": scenario_version,
        "recorded_at": clean_recorded_at,
        "unit": clean_unit,
        "environment_type": environment_type,
        "value": value,
        "source_receipt_ref": clean_receipt_ref,
        "evidence_class": "measurement" if is_measurement else "simulation",
        "is_physical_measurement": is_measurement,
        "counts_as_bench_measurement_pass": bool(verdict == "PASS" and is_measurement),
    }
    if notes is not None:
        body["notes"] = _require_non_empty_str(notes, "notes")
    return {**body, "record_sha256": _canonical_sha256(body)}


def link_deployment_evidence(
    deployment_id: str,
    raw_records: Sequence[Mapping[str, Any]],
    *,
    require_physical_measurement: bool = True,
) -> dict[str, Any]:
    """Import bench evidence records for one deployment and compute an honest receipt status."""
    clean_deployment_id = _require_non_empty_str(deployment_id, "deployment_id")
    by_test_id: dict[str, dict[str, Any]] = {}
    duplicates_ignored = 0

    for item in raw_records:
        if not isinstance(item, Mapping):
            raise ValueError("each evidence record must be a mapping")
        record = build_bench_evidence_record(
            test_id=item["test_id"],
            deployment_id=item["deployment_id"],
            verdict=item["verdict"],
            scenario_version=item["scenario_version"],
            recorded_at=item["recorded_at"],
            unit=item["unit"],
            environment_type=item["environment_type"],
            value=item["value"],
            source_receipt_ref=item["source_receipt_ref"],
            notes=item.get("notes"),
        )
        if record["deployment_id"] != clean_deployment_id:
            raise ValueError(
                f"evidence record {record['test_id']!r} targets deployment "
                f"{record['deployment_id']!r}, expected {clean_deployment_id!r}"
            )
        existing = by_test_id.get(record["test_id"])
        if existing is not None:
            if existing["record_sha256"] != record["record_sha256"]:
                raise ValueError(f"conflicting duplicate evidence for test_id {record['test_id']!r}")
            duplicates_ignored += 1
            continue
        by_test_id[record["test_id"]] = record

    records = [by_test_id[key] for key in sorted(by_test_id)]
    measurement_count = sum(1 for r in records if r["is_physical_measurement"])
    simulation_count = sum(1 for r in records if not r["is_physical_measurement"])
    any_fail = any(r["verdict"] == "FAIL" for r in records)

    if not records:
        status = "NO_EVIDENCE"
    elif any_fail:
        status = "FAIL"
    elif require_physical_measurement and measurement_count == 0:
        status = "SIMULATION_ONLY"
    else:
        status = "PASS"

    return {
        "schema": DEPLOYMENT_EVIDENCE_LINK_SCHEMA,
        "deployment_id": clean_deployment_id,
        "status": status,
        "require_physical_measurement": require_physical_measurement,
        "measurement_count": measurement_count,
        "simulation_count": simulation_count,
        "duplicates_ignored": duplicates_ignored,
        "records": records,
        "production_deployment_verified": False,
    }
