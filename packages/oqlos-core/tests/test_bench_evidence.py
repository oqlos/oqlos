"""Tests for bench-test-to-deployment evidence linking (OQ-01)."""

import pytest

from oqlos.core.bench_evidence import (
    BENCH_EVIDENCE_SCHEMA,
    DEPLOYMENT_EVIDENCE_LINK_SCHEMA,
    build_bench_evidence_record,
    link_deployment_evidence,
)


def _sample_record(**overrides):
    base = {
        "test_id": "bench-pressure-001",
        "deployment_id": "deploy-2026-12-24-a",
        "verdict": "PASS",
        "scenario_version": 6,
        "recorded_at": "2026-12-24T09:15:00Z",
        "unit": "bar",
        "environment_type": "hardware_bench",
        "value": 1.45,
        "source_receipt_ref": "receipt:bench:001",
    }
    base.update(overrides)
    return base


def test_physical_measurement_preserves_metadata_and_passes():
    linked = link_deployment_evidence("deploy-2026-12-24-a", [_sample_record()])
    assert linked["schema"] == DEPLOYMENT_EVIDENCE_LINK_SCHEMA
    assert linked["status"] == "PASS"
    assert linked["measurement_count"] == 1
    assert linked["simulation_count"] == 0
    assert linked["production_deployment_verified"] is False

    rec = linked["records"][0]
    assert rec["schema"] == BENCH_EVIDENCE_SCHEMA
    assert rec["scenario_version"] == 6
    assert rec["recorded_at"] == "2026-12-24T09:15:00Z"
    assert rec["unit"] == "bar"
    assert rec["environment_type"] == "hardware_bench"
    assert rec["evidence_class"] == "measurement"
    assert rec["is_physical_measurement"] is True
    assert rec["counts_as_bench_measurement_pass"] is True
    assert len(rec["record_sha256"]) == 64


def test_simulation_pass_is_distinguished_from_physical_measurement():
    sim = _sample_record(test_id="sim-001", environment_type="simulation", source_receipt_ref="receipt:sim:001")
    linked = link_deployment_evidence("deploy-2026-12-24-a", [sim], require_physical_measurement=True)
    assert linked["status"] == "SIMULATION_ONLY"
    assert linked["measurement_count"] == 0
    assert linked["simulation_count"] == 1
    rec = linked["records"][0]
    assert rec["evidence_class"] == "simulation"
    assert rec["is_physical_measurement"] is False
    assert rec["counts_as_bench_measurement_pass"] is False


def test_fail_verdict_and_empty_evidence_never_report_pass():
    assert link_deployment_evidence("deploy-x", [])["status"] == "NO_EVIDENCE"

    hw_pass = _sample_record(test_id="hw-1", deployment_id="deploy-x")
    sim_fail = _sample_record(
        test_id="sim-2",
        deployment_id="deploy-x",
        verdict="FAIL",
        environment_type="dry_run",
        source_receipt_ref="receipt:sim:2",
    )
    linked = link_deployment_evidence("deploy-x", [hw_pass, sim_fail])
    assert linked["status"] == "FAIL"


def test_duplicate_idempotency_and_validation_rejections():
    rec = _sample_record()
    dedup = link_deployment_evidence("deploy-2026-12-24-a", [rec, dict(rec)])
    assert dedup["duplicates_ignored"] == 1
    assert len(dedup["records"]) == 1

    with pytest.raises(ValueError, match="conflicting duplicate"):
        link_deployment_evidence("deploy-2026-12-24-a", [rec, _sample_record(value=9.99)])

    with pytest.raises(ValueError, match="targets deployment"):
        link_deployment_evidence("other-deploy", [rec])

    with pytest.raises(ValueError, match="timezone"):
        build_bench_evidence_record(**_sample_record(recorded_at="2026-12-24T09:15:00"))

    with pytest.raises(ValueError, match="unsupported scenario_version"):
        build_bench_evidence_record(**_sample_record(scenario_version=99))

    with pytest.raises(ValueError, match="verdict"):
        build_bench_evidence_record(**_sample_record(verdict="SKIPPED"))
