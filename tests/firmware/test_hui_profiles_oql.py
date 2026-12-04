"""Tests for OQL-sourced HUI profiles (MAP → OQL migration slice 1)."""

from __future__ import annotations

from pathlib import Path

from oqlos.hardware import hui_hold, hui_lung_recipe, hui_valve
from oqlos.hardware.hui_profiles_oql import (
    build_hold_profiles_from_sets,
    build_lung_profile_from_sets,
    build_valve_specs_from_sets,
    clear_oql_hui_profiles_cache,
    parse_hui_profile_sets,
)


SAMPLE = """
VERSION: 5
CONFIG:
  SET 'hui.hold.head-inflate.valves_on' 'valve-8,valve-1'
  SET 'hui.hold.head-inflate.pump_pct' '12.5'
  SET 'hui.valve.wc-press.valve_id' 'valve-99'
  SET 'hui.valve.wc-press.value' 'true'
  SET 'hui.lung.valve_id' 'valve-8'
  SET 'hui.lung.stroke_steps' '2500'
  SET 'hui.lung.speed_steps_per_second' '12000'
  SET 'hui.lung.max_steps_per_second' '12000'
  SET 'hui.lung.ramp_seconds' '0.25'
  SET 'hui.lung.pause' '0.1'
  SET 'hui.lung.cycles' '20'
  SET 'hui.lung.stop_at_limit' 'false'
  SET 'other.key' 'ignore'
"""


def test_parse_and_build_hold_profiles() -> None:
    sets = parse_hui_profile_sets(SAMPLE)
    assert "hui.hold.head-inflate.valves_on" in sets
    profiles = build_hold_profiles_from_sets(sets)
    assert profiles["head-inflate"]["valves_on"] == ("valve-8", "valve-1")
    assert profiles["head-inflate"]["pump_pct"] == 12.5


def test_parse_and_build_valve_specs() -> None:
    sets = parse_hui_profile_sets(SAMPLE)
    specs = build_valve_specs_from_sets(sets)
    assert specs["wc-press"] == {"valve_id": "valve-99", "value": True}


def test_parse_and_build_lung_profile() -> None:
    sets = parse_hui_profile_sets(SAMPLE)
    profile = build_lung_profile_from_sets(sets)
    assert profile == {
        "valve_id": "valve-8",
        "stroke_steps": 2500,
        "speed_steps_per_second": 12000,
        "max_steps_per_second": 12000,
        "ramp_seconds": 0.25,
        "pause": 0.1,
        "cycles": 20,
        "stop_at_limit": False,
    }


def test_parse_and_build_lung_profile_continuous_cycles() -> None:
    sample_continuous = """
    CONFIG:
      SET 'hui.lung.cycles' '0'
      SET 'hui.lung.valve_id' 'valve-8'
    """
    sets = parse_hui_profile_sets(sample_continuous)
    profile = build_lung_profile_from_sets(sets)
    assert profile["cycles"] == 0
    assert profile["valve_id"] == "valve-8"



def test_oql_profiles_override_normalized_config_and_defaults(tmp_path: Path, monkeypatch) -> None:
    oql_file = tmp_path / "hui-profiles.oql"
    oql_file.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setenv("OQLOS_HUI_PROFILES_OQL", str(oql_file))
    clear_oql_hui_profiles_cache()

    monkeypatch.setattr(
        hui_hold,
        "_configured_hui_hold_profiles",
        lambda: {"head-inflate": {"valves_on": ("valve-5", "valve-2"), "pump_pct": 70.0}},
    )
    profiles = hui_hold.get_hui_hold_profiles()
    assert profiles["head-inflate"]["valves_on"] == ("valve-8", "valve-1")
    assert profiles["head-inflate"]["pump_pct"] == 12.5

    monkeypatch.setattr(
        hui_valve,
        "_configured_hui_valve_specs",
        lambda: {"wc-press": {"valve_id": "valve-wc", "value": True}},
    )
    specs = hui_valve.get_hui_valve_specs()
    assert specs["wc-press"]["valve_id"] == "valve-99"

    monkeypatch.setattr(hui_lung_recipe, "_configured_hui_lung_profile", lambda: {})
    args = hui_lung_recipe.get_hui_lung_reciprocate_args()
    assert hui_lung_recipe.get_hui_lung_valve_id() == "valve-8"
    assert args["stroke_steps"] == 2500
    assert args["speed"] == 120_000_000
    assert args["ramp_seconds"] == 0.25
    assert args["pause"] == 0.1
    assert hui_lung_recipe.get_hui_lung_stop_at_limit(fallback=True) is False

    clear_oql_hui_profiles_cache()


def test_hold_stagger_is_optional_and_strict():
    import pytest
    sets = parse_hui_profile_sets(SAMPLE)
    assert "valve_stagger_ms" not in build_hold_profiles_from_sets(sets)["head-inflate"]
    key = "hui.hold.head-inflate.valve_stagger_ms"
    for value in ("0", "100", "250", "1000", "2000"):
        assert build_hold_profiles_from_sets({**sets, key: value})["head-inflate"]["valve_stagger_ms"] == int(value)
    for value in ("-1", "2001", "NaN", "250.5", "bad"):
        with pytest.raises(ValueError, match="valve_stagger_ms"):
            build_hold_profiles_from_sets({**sets, key: value})


def test_timing_and_lease_config_from_sets():
    from oqlos.hardware.hui_profiles_oql import build_timing_config_from_sets
    sample = """
    VERSION: 6
    CONFIG:
      SET 'hui.timing.valve_stagger_ms' '20'
      SET 'hui.timing.min_hold_ms' '1500'
      SET 'hui.timing.skip_idle_pump_off' 'true'
      SET 'hui.lease.ttl_ms' '7500'
      SET 'hui.lease.renew_interval_seconds' '2.0'
      SET 'hui.lease.reuse_active' 'true'
      SET 'hui.discovery.ttl_seconds' '120'
      SET 'hui.capability.token_ttl_seconds' '7200'
    """
    sets = parse_hui_profile_sets(sample)
    cfg = build_timing_config_from_sets(sets)
    assert cfg["valve_stagger_ms"] == 20
    assert cfg["min_hold_ms"] == 1500
    assert cfg["skip_idle_pump_off"] is True
    assert cfg["lease_ttl_ms"] == 7500
    assert cfg["lease_renew_interval_seconds"] == 2.0
    assert cfg["lease_reuse_active"] is True
    assert cfg["discovery_ttl_seconds"] == 120.0
    assert cfg["capability_token_ttl_seconds"] == 7200


def test_db_overlay_without_driver_warns_instead_of_silently_dropping(
    monkeypatch, caplog
) -> None:
    """A missing database driver must not silently strip every override."""
    import logging

    monkeypatch.delenv("CONFIG_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://operator:secret@127.0.0.1:1/rig")
    clear_oql_hui_profiles_cache()
    from oqlos.hardware.hui_profiles_oql import _load_sets_from_db

    with caplog.at_level(logging.WARNING):
        assert _load_sets_from_db() == {}

    assert any("HUI config overlay" in record.getMessage() for record in caplog.records)
    # Credentials from the URL never reach the log.
    assert "secret" not in caplog.text


def test_sqlite_overlay_is_read_without_sqlalchemy(tmp_path: Path, monkeypatch) -> None:
    """The stdlib fallback keeps the overlay working where SQLAlchemy is absent."""
    import json
    import sqlite3

    db_file = tmp_path / "overlay.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE config_sections (section TEXT PRIMARY KEY, data TEXT, updated_at TEXT)")
    conn.execute(
        "INSERT INTO config_sections VALUES ('hardware-hui-config', ?, '2026-12-04T00:00:00Z')",
        (json.dumps({"timing": {"min_hold_ms": 7}}),),
    )
    conn.commit()
    conn.close()

    monkeypatch.delenv("CONFIG_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    clear_oql_hui_profiles_cache()
    from oqlos.hardware.hui_profiles_oql import load_oql_hui_timing_config

    assert load_oql_hui_timing_config()["min_hold_ms"] == 7


def test_oql_profiles_load_from_db_overlay(tmp_path: Path, monkeypatch) -> None:
    import json
    import sqlite3
    db_file = tmp_path / "test_config.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE config_sections (section TEXT PRIMARY KEY, data TEXT, updated_at TEXT)")
    payload = {
        "timing": {"min_hold_ms": 42, "valve_stagger_ms": 15},
        "lease": {"ttl_ms": 4500},
        "lung": {"cycles": 0, "stroke_steps": 9999},
        "holds": {"head-inflate": {"valves": "1,2", "pump_pct": 88.0}},
    }
    conn.execute("INSERT INTO config_sections VALUES ('hardware-hui-config', ?, '2026-09-23T00:00:00Z')", (json.dumps(payload),))
    conn.commit()
    conn.close()

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    clear_oql_hui_profiles_cache()
    from oqlos.hardware.hui_profiles_oql import load_oql_hui_timing_config, load_oql_hui_hold_profiles, load_oql_hui_lung_profile
    timing = load_oql_hui_timing_config()
    assert timing["min_hold_ms"] == 42
    assert timing["valve_stagger_ms"] == 15
    assert timing["lease_ttl_ms"] == 4500

    holds = load_oql_hui_hold_profiles()
    assert holds["head-inflate"]["valves_on"] == ("1", "2")
    assert holds["head-inflate"]["pump_pct"] == 88.0

    lung = load_oql_hui_lung_profile()
    assert lung["cycles"] == 0
    assert lung["stroke_steps"] == 9999

    clear_oql_hui_profiles_cache()

