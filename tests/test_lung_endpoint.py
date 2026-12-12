"""The lung endpoint resolves from a node name OR an address (ticket-012)."""

from __future__ import annotations

import pytest

from oqlos.hardware.lung_endpoint import (
    DEFAULT_BASE_URL,
    LungEndpoint,
    lung_base_url,
    resolve_lung_endpoint,
)


@pytest.mark.parametrize(
    ("value", "expected_base_url"),
    [
        ("displaynet", "http://displaynet:8205"),
        ("displaynet:9000", "http://displaynet:9000"),
        ("192.168.188.243", "http://192.168.188.243:8205"),
        ("http://10.0.0.5:8205", "http://10.0.0.5:8205"),
        ("http://10.0.0.5:8205/", "http://10.0.0.5:8205"),
        ("https://lung.example", "https://lung.example:8205"),
    ],
)
def test_address_or_node_name_resolves_to_sidecar(value, expected_base_url):
    endpoint = resolve_lung_endpoint({"OQLOS_LUNG_MOTOR_URL": value})
    assert endpoint.connection_type == "http"
    assert endpoint.base_url == expected_base_url
    assert endpoint.source == "OQLOS_LUNG_MOTOR_URL"


@pytest.mark.parametrize(
    ("value", "serial_port", "serial_number"),
    [
        ("usb", None, None),
        ("usb://", None, None),
        ("usb://serial-number=E663B035974F792A", None, "E663B035974F792A"),
        ("usb://serial-port=/dev/ttyACM0", "/dev/ttyACM0", None),
        ("/dev/serial/by-id/usb-Pololu_Tic_T249-if00", "/dev/serial/by-id/usb-Pololu_Tic_T249-if00", None),
        ("serial:/dev/ttyACM1", "/dev/ttyACM1", None),
    ],
)
def test_usb_selector_resolves_to_local_device(value, serial_port, serial_number):
    endpoint = resolve_lung_endpoint({"OQLOS_LUNG_MOTOR_URL": value})
    assert endpoint.connection_type == "usb"
    assert endpoint.base_url is None
    assert endpoint.serial_port == serial_port
    assert endpoint.serial_number == serial_number


def test_first_configured_name_wins():
    endpoint = resolve_lung_endpoint(
        {
            "OQLOS_LUNG_MOTOR_URL": "firstnode",
            "STACKNET_TIC249_SIDECAR_URL": "http://second:8205",
        }
    )
    assert endpoint.base_url == "http://firstnode:8205"


def test_legacy_sidecar_name_is_accepted():
    endpoint = resolve_lung_endpoint({"STACKNET_TIC249_SIDECAR_URL": "displaynet"})
    assert endpoint.base_url == "http://displaynet:8205"
    assert endpoint.source == "STACKNET_TIC249_SIDECAR_URL"


def test_node_selector_used_when_no_url_is_set():
    endpoint = resolve_lung_endpoint({"OQLOS_HARDWARE_NODE": "stacknet"})
    assert endpoint.base_url == "http://stacknet:8205"
    assert endpoint.source == "OQLOS_HARDWARE_NODE"


def test_port_override_applies_to_bare_nodes_only():
    env = {"OQLOS_LUNG_MOTOR_URL": "displaynet", "OQLOS_LUNG_MOTOR_PORT": "9105"}
    assert resolve_lung_endpoint(env).base_url == "http://displaynet:9105"
    explicit = {"OQLOS_LUNG_MOTOR_URL": "displaynet:8205", "OQLOS_LUNG_MOTOR_PORT": "9105"}
    assert resolve_lung_endpoint(explicit).base_url == "http://displaynet:8205"


def test_default_is_loopback_sidecar():
    assert resolve_lung_endpoint({}) == LungEndpoint(
        connection_type="http", base_url=DEFAULT_BASE_URL
    )


@pytest.mark.parametrize("value", ["ftp://host/x", "displaynet:notaport", "usb://bogus=1"])
def test_invalid_values_are_rejected(value):
    with pytest.raises(ValueError):
        resolve_lung_endpoint({"OQLOS_LUNG_MOTOR_URL": value})


def test_connection_params_follow_connection_type():
    http = resolve_lung_endpoint({"OQLOS_LUNG_MOTOR_URL": "displaynet"})
    assert http.connection_params() == {"base_url": "http://displaynet:8205"}
    usb = resolve_lung_endpoint({"OQLOS_LUNG_MOTOR_URL": "usb://serial-number=ABC"})
    assert usb.connection_params() == {"serial_number": "ABC"}


def test_lung_base_url_rejects_usb_configuration():
    with pytest.raises(ValueError, match="USB"):
        lung_base_url({"OQLOS_LUNG_MOTOR_URL": "usb"})
    assert lung_base_url({"OQLOS_LUNG_MOTOR_URL": "displaynet"}) == "http://displaynet:8205"


def test_motor_tic249_configuration_uses_the_same_resolver():
    from oqlos.hardware.configuration import resolve_effective_hardware_configuration
    from oqlos.hardware.configuration_models import HardwareConfiguration
    from oqlos.hardware.plugins.base import PluginConfig

    config = HardwareConfiguration(
        plugins={
            "motor-tic249": PluginConfig(
                plugin_id="motor-tic249",
                connection_type="http",
                connection_params={"base_url": "http://127.0.0.1:8205"},
            )
        }
    )
    effective, overrides = resolve_effective_hardware_configuration(
        config, {"OQLOS_LUNG_MOTOR_URL": "displaynet"}
    )
    plugin = effective.plugins["motor-tic249"]
    assert plugin.connection_params["base_url"] == "http://displaynet:8205"
    assert any(item["path"] == "plugins.motor-tic249.connection" for item in overrides)

    usb_effective, _ = resolve_effective_hardware_configuration(
        config, {"OQLOS_LUNG_MOTOR_URL": "usb://serial-number=ABC"}
    )
    usb_plugin = usb_effective.plugins["motor-tic249"]
    assert usb_plugin.connection_type == "usb"
    assert usb_plugin.connection_params == {"serial_number": "ABC"}
