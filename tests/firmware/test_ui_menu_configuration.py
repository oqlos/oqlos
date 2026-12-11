"""UI menu configuration: model codecs and the configuration API."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from oqlos.api.main import app
from oqlos.hardware.configuration import (
    HardwareConfiguration,
    load_hardware_configuration,
    parse_hardware_configuration,
    serialize_hardware_configuration,
)

MENU = {
    "schema": "wellmanifest.menu/v1",
    "orientation": "vertical",
    "labels": False,
    "toggle": {
        "icon": "menu",
        "shortClick": "orientation",
        "longPressMs": 600,
        "longPress": "labels",
    },
    "groupLabels": {"hardware": "Hardware"},
    "items": [
        {
            "id": "status",
            "path": "/status",
            "labelKey": "nav.hardware",
            "icon": "status",
            "order": 10,
            "group": "hardware",
            "roles": ["operator"],
        }
    ],
    "roleOverrides": {"operator": {}},
    "userOverrides": {},
}


def _config() -> HardwareConfiguration:
    return HardwareConfiguration.model_validate(
        {"schemaVersion": "hardware-configuration-v1", "ui": {"menu": MENU}}
    )


def test_ui_menu_roundtrips_all_codecs(tmp_path) -> None:
    config = _config()
    assert config.ui["menu"] == MENU
    for fmt in ("yaml", "json", "oql"):
        text = serialize_hardware_configuration(config, fmt)
        parsed = parse_hardware_configuration(text, fmt)
        assert parsed.ui["menu"] == MENU


def test_ui_menu_api_get_put(tmp_path, monkeypatch) -> None:
    path = tmp_path / "oqlos.yaml"
    path.write_text(
        "schemaVersion: hardware-configuration-v1\n"
        "ui:\n"
        "  menu:\n"
        "    schema: wellmanifest.menu/v1\n"
        "    orientation: horizontal\n"
        "    labels: true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OQLOS_CONFIG_PATH", str(path))
    client = TestClient(app)

    before = client.get("/api/v3/hardware/configuration/ui/menu")
    assert before.status_code == 200, before.text
    assert before.json()["menu"]["orientation"] == "horizontal"

    forbidden = client.put(
        "/api/v3/hardware/configuration/ui/menu", json={"menu": MENU}
    )
    assert forbidden.status_code == 403

    saved = client.put(
        "/api/v3/hardware/configuration/ui/menu",
        json={"menu": MENU},
        headers={"X-Connect-Role": "system"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["persisted"] is True
    assert load_hardware_configuration(path).ui["menu"] == MENU

    after = client.get("/api/v3/hardware/configuration/ui/menu")
    assert after.status_code == 200
    assert after.json()["menu"] == MENU
