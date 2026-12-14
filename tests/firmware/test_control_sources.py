import asyncio
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from oqlos.api import control_source_routes as api
from oqlos.hardware import control_sources as store
from oqlos.hardware.plugins import stacknet_motor
from oqlos.hardware.plugins.base import PluginConfig
from oqlos.hardware.plugins.motor import MotorPlugin
from oqlos.hardware.valve_controller import valve_controller_preference


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("OQLOS_CONTROL_SOURCES_PATH", str(tmp_path / "sources.json"))
    monkeypatch.setattr(store, "LOCK", asyncio.Lock())


@pytest.mark.asyncio
async def test_settings_persist_and_detect_conflicts(monkeypatch):
    idle = AsyncMock()
    monkeypatch.setattr(api, "ensure_idle", idle)
    initial = await api.get_sources()
    selected = {**initial["sources"], "pump": "stacknet", "valves": "boardnet"}
    saved = await api.update_sources(api.ControlSourceUpdate(sources=selected, revision=initial["revision"]))
    assert (await api.get_sources()) == saved
    assert saved["sources"] == selected
    assert saved["revision"] != initial["revision"]
    assert idle.await_count == 2
    with pytest.raises(HTTPException) as error:
        await api.update_sources(api.ControlSourceUpdate(sources=store.DEFAULTS, revision=initial["revision"]))
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_active_device_prevents_all_changes(monkeypatch):
    monkeypatch.setattr(api, "ensure_idle", AsyncMock(side_effect=HTTPException(409, "active")))
    initial = await api.get_sources()
    with pytest.raises(HTTPException):
        await api.update_sources(api.ControlSourceUpdate(
            sources={**store.DEFAULTS, "stepper": "stacknet"}, revision=initial["revision"]))
    assert await api.get_sources() == initial
    assert not store.config_path().exists()


@pytest.mark.parametrize("sources", [{}, {**store.DEFAULTS, "extra": "boardnet"}, {**store.DEFAULTS, "pump": "auto"}])
@pytest.mark.asyncio
async def test_invalid_selection_rejected(sources):
    with pytest.raises(HTTPException) as error:
        await api.update_sources(api.ControlSourceUpdate(sources=sources, revision="anything"))
    assert error.value.status_code == 422


def test_explicit_valve_selection_has_no_automatic_fallback(monkeypatch):
    monkeypatch.setenv("OQLOS_VALVE_CONTROLLER", "io-m5-4in8out")
    store.save({**store.DEFAULTS, "valves": "boardnet"})
    assert valve_controller_preference() == ["modbus-io"]
    store.save({**store.DEFAULTS, "valves": "stacknet"})
    assert valve_controller_preference() == ["io-m5-4in8out"]


@pytest.mark.asyncio
async def test_motor_routes_every_command_and_can_return_to_boardnet(monkeypatch):
    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="http", connection_params={"base_url": "http://localhost:8203"}))
    plugin._execute_boardnet_command = AsyncMock(return_value={"success": True, "node": "boardnet"})
    remote = AsyncMock(return_value={"success": True, "node": "stacknet"})
    monkeypatch.setattr(stacknet_motor, "execute", remote)
    assert (await plugin.execute_command("stop", {}))["node"] == "boardnet"
    store.save({**store.DEFAULTS, "pump": "stacknet"})
    assert (await plugin.execute_command("stop", {}))["node"] == "stacknet"
    store.save(store.DEFAULTS)
    assert (await plugin.execute_command("stop", {}))["node"] == "boardnet"
    assert plugin._execute_boardnet_command.await_count == 2
    remote.assert_awaited_once_with("pump", "stop", {})


@pytest.mark.asyncio
async def test_corrupt_settings_do_not_fall_back_to_boardnet():
    store.config_path().write_text("broken")
    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="http"))
    plugin._execute_boardnet_command = AsyncMock()
    assert (await plugin.execute_command("set_speed", {"power_pct": 50}))["success"] is False
    plugin._execute_boardnet_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_stacknet_pwm_scaling_and_stop(monkeypatch):
    request = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(stacknet_motor, "request", request)
    result = await stacknet_motor.execute("pump", "set_speed", {"power_pct": 100})
    assert result["success"] is True
    assert request.await_args_list[0].args[1]["command"] == "lease_acquire"
    lease_id = request.await_args_list[0].args[1]["params"]["lease_id"]
    assert request.await_args_list[1].args == (
        "pump",
        {"command": "pump_run", "params": {"duty_raw": 255, "lease_id": lease_id}},
    )
    request.reset_mock()
    assert (await stacknet_motor.execute("pump", "set", {"power_pct": 50}))["success"] is True
    assert request.await_args_list[1].args[1]["command"] == "pump_run"
    assert request.await_args_list[1].args[1]["params"]["duty_raw"] == 128
    request.reset_mock()
    await stacknet_motor.execute("pump", "set_speed", {"power_pct": 0})
    request.assert_awaited_once_with("pump", {"command": "pump_stop", "params": {}})
    request.reset_mock()
    await stacknet_motor.execute("pump", "stop", {})
    request.assert_awaited_once_with("pump", {"command": "pump_stop", "params": {}})


@pytest.mark.asyncio
async def test_stacknet_pump_run_failure_issues_pump_stop_failsafe(monkeypatch):
    seen = []

    async def fake_request(device, body=None):
        seen.append((device, body))
        if body["command"] == "pump_run":
            raise ValueError("pump busy")
        return {"ok": True}

    monkeypatch.setattr(stacknet_motor, "request", fake_request)
    result = await stacknet_motor.execute("pump", "set_speed", {"power_pct": 60})
    assert result["success"] is False
    assert [b["command"] for _, b in seen] == ["lease_acquire", "pump_run", "pump_stop"]


@pytest.mark.asyncio
async def test_stacknet_stepper_stop_and_unsupported_cycles(monkeypatch):
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(stacknet_motor, "request", request)
    assert (await stacknet_motor.execute("stepper", "stop", {}))["success"]
    assert [call.args[1]["action"] for call in request.await_args_list] == ["halt", "deenergize"]
    request.reset_mock()
    result = await stacknet_motor.execute("stepper", "reciprocate", {"steps": 500})
    assert result["success"] is False
    assert "BoardNet" in result["error"]
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_stacknet_stepper_arm_and_bounded_move(monkeypatch):
    request = AsyncMock(return_value={"ok": True, "operation": 7})
    monkeypatch.setattr(stacknet_motor, "request", request)

    result = await stacknet_motor.execute("stepper", "arm", {})
    assert result["success"] is True
    request.assert_awaited_once_with("stepper", {"action": "arm"})

    request.reset_mock()
    result = await stacknet_motor.execute(
        "stepper", "bounded_move", {"offset": -500, "speed": 2000}
    )
    assert result["success"] is True
    request.assert_awaited_once_with(
        "stepper", {"action": "bounded_move", "offset": -500, "speed": 2000}
    )


@pytest.mark.asyncio
async def test_stacknet_stepper_bounded_move_rejects_bad_params(monkeypatch):
    request = AsyncMock()
    monkeypatch.setattr(stacknet_motor, "request", request)

    for params in ({"offset": 0, "speed": 2000}, {"offset": 500, "speed": 0}, {"offset": 20000, "speed": 1}):
        result = await stacknet_motor.execute("stepper", "bounded_move", params)
        assert result["success"] is False
    request.assert_not_awaited()


@pytest.mark.parametrize("power", [-1, 101, float("nan"), True])
@pytest.mark.asyncio
async def test_invalid_pump_power_never_writes(monkeypatch, power):
    request = AsyncMock()
    monkeypatch.setattr(stacknet_motor, "request", request)
    assert (await stacknet_motor.execute("pump", "set_speed", {"power_pct": power}))["success"] is False
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_credentials_prevent_stacknet_writes(monkeypatch):
    monkeypatch.delenv("STACKNET_OQL_TOKEN", raising=False)
    with pytest.raises(ValueError, match="poświadczeń"):
        await stacknet_motor.request("pump", {"action": "enable"})


@pytest.mark.parametrize("device,data,allowed", [
    ("pump", {"enabled": False, "duty": 0, "duty_raw": 0}, True),
    ("pump", {"enabled": False}, False),
    ("pump", {"enabled": True, "duty_raw": 0}, False),
    ("pump", {"enabled": False, "power_pct": 0, "duty_raw": 100}, False),
    ("stepper", {"energized": False, "velocity": 0}, True),
    ("stepper", {"energized": False, "velocity": 100}, False),
    ("stepper", {"energized": False, "reciprocating_active": True}, False),
    ("stepper", {}, False),
])
@pytest.mark.asyncio
async def test_switch_checks_real_boardnet_status(monkeypatch, device, data, allowed):
    import httpx
    from oqlos.api import hardware_gateway
    response = httpx.Response(200, json=data, request=httpx.Request("GET", "http://boardnet/api/status"))
    plugin = SimpleNamespace(
        config=SimpleNamespace(connection_type="http"),
        _client=SimpleNamespace(get=AsyncMock(return_value=response)),
        _base_url="http://boardnet",
    )
    gateway = SimpleNamespace(is_real=True, _get_or_connect_plugin=AsyncMock(return_value=plugin))
    monkeypatch.setattr(hardware_gateway, "get_hardware_gateway", lambda: gateway)
    if allowed:
        await api.ensure_idle(device, {"boardnet"})
    else:
        with pytest.raises(HTTPException):
            await api.ensure_idle(device, {"boardnet"})


@pytest.mark.asyncio
async def test_explicit_boardnet_disables_stacknet_exact_replace_but_keeps_emergency_off(monkeypatch):
    from oqlos.hardware import plugin_gateway as module
    gateway = module.PluginHardwareGateway(mode="mock")
    monkeypatch.setattr(type(gateway), "is_real", property(lambda self: True))
    monkeypatch.setattr(module, "ensure_power_safe", AsyncMock())
    gateway._plugin_configs = {key: PluginConfig(plugin_id=key) for key in ("modbus-io", "io-m5-4in8out")}
    gateway._plugins = {key: SimpleNamespace(execute_command=AsyncMock(return_value={"success": True})) for key in gateway._plugin_configs}
    store.save({**store.DEFAULTS, "valves": "boardnet"})
    assert gateway.supports_exact_valve_replace() is False
    assert await gateway.replace_valves_exact(("valve-nc",)) is None
    await gateway.set_valve("valve-nc", True)
    gateway._plugins["io-m5-4in8out"].execute_command.assert_not_awaited()
    await gateway.all_valves_off()
    gateway._plugins["io-m5-4in8out"].execute_command.assert_awaited_once_with("all_outputs_off", {})


@pytest.mark.asyncio
async def test_stacknet_http_transport_uses_oql_endpoint_and_preserves_port(monkeypatch):
    import json
    import httpx
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"success": True, "data": {"ok": True}})
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(stacknet_motor.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setenv("STACKNET_RUNTIME_URL", "http://stacknet.test:8080")
    monkeypatch.setenv("STACKNET_OQL_TOKEN", "test-token")
    monkeypatch.delenv("MASKAUTH_URL", raising=False)
    await stacknet_motor.request("stepper", {"action": "halt"})
    assert str(calls[0].url) == "http://stacknet.test:8080/api/v1/oql"
    assert calls[0].headers["X-OQL-Token"] == "test-token"
    assert calls[0].headers["X-Correlation-ID"].startswith("boardnet-")
    assert calls[0].headers["Idempotency-Key"]
    assert calls[0].method == "POST"
    assert json.loads(calls[0].content) == {"command": "halt", "params": {}}


@pytest.mark.asyncio
async def test_stacknet_pump_uses_maskauth_scopes_and_oql_status(monkeypatch):
    import json
    import httpx
    from oqlos.hardware.plugins import _m5_core_http

    calls = []
    minted = []

    class FakeCapClient:
        def token(self, capability: str, resource: str) -> str:
            minted.append((capability, resource))
            return f"cap-{capability}"

    def respond(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "pump_control_contract": "dri0050-duty-enable-v1",
                        "pump": {"valid": True, "enabled": True, "duty_raw": 128},
                    },
                },
            )
        return httpx.Response(200, json={"success": True, "data": {"duty_raw": 191}})

    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        stacknet_motor.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=httpx.MockTransport(respond)),
    )
    monkeypatch.setattr(stacknet_motor, "build_maskauth_client_from_env", lambda timeout=5.0: FakeCapClient())
    monkeypatch.setenv("STACKNET_RUNTIME_URL", "http://192.168.188.164:8080")
    monkeypatch.delenv("STACKNET_OQL_TOKEN", raising=False)

    status_res = await stacknet_motor.execute("pump", "status", {})
    assert status_res["success"] is True
    assert status_res["data"]["pwm_value"] == 128
    assert status_res["data"]["power_pct"] == 50.2
    assert str(calls[0].url) == "http://192.168.188.164:8080/api/v1/oql/status"

    run_res = await stacknet_motor.execute("pump", "set_speed", {"power_pct": 75})
    assert run_res["success"] is True
    assert minted == [
        ("hardware.node.output.set", "hardware-node:stacknet/output/lease"),
        ("hardware.node.pump.control", "hardware-node:stacknet/pump/pwm"),
    ]
    assert calls[1].headers["Authorization"] == "Bearer cap-hardware.node.output.set"
    assert calls[2].headers["Authorization"] == "Bearer cap-hardware.node.pump.control"
    assert json.loads(calls[2].content)["command"] == "pump_run"
    assert _m5_core_http.CoreS3HttpClient._authorization_scope("pump_stop", {}) == (
        "hardware.node.pump.stop",
        "hardware-node:stacknet/pump/pwm",
    )


@pytest.mark.asyncio
async def test_stacknet_404_and_legacy_paths_report_configuration_error(monkeypatch):
    import httpx

    def respond_404(request):
        return httpx.Response(404, text="404 Nothing matches the given URI")

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond_404))
    monkeypatch.setattr(stacknet_motor.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setenv("STACKNET_RUNTIME_URL", "http://stacknet.test:8080")
    monkeypatch.setenv("STACKNET_OQL_TOKEN", "test-token")

    res = await stacknet_motor.execute("pump", "stop", {})
    assert res["success"] is False
    assert "404" in res["error"]
    assert "/api/v1/oql" in res["error"]
    assert "Błąd połączenia lub autoryzacji" not in res["error"]

    monkeypatch.setenv("STACKNET_MOTOR_URL", "http://stacknet.test:8080/api/v1/dri0050")
    res_legacy = await stacknet_motor.execute("pump", "status", {})
    assert res_legacy["success"] is False
    assert "konfiguracji" in res_legacy["error"]
    assert "/api/v1/oql" in res_legacy["error"]


@pytest.mark.asyncio
async def test_corrupt_settings_still_attempt_stop_on_both_motors(monkeypatch):
    store.config_path().write_text("broken")
    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="http"))
    plugin._execute_boardnet_command = AsyncMock(return_value={"success": True})
    remote = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(stacknet_motor, "execute", remote)
    assert (await plugin.execute_command("stop", {}))["success"] is True
    plugin._execute_boardnet_command.assert_awaited_once_with("stop", {"stop_at_limit": False})
    remote.assert_awaited_once_with("pump", "stop", {})


@pytest.mark.asyncio
async def test_returning_to_boardnet_reconnects_modbus_transport():
    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="modbus-rtu"))
    plugin.connect = AsyncMock(return_value=True)
    plugin._execute_boardnet_command = AsyncMock(return_value={"success": True})
    assert (await plugin.execute_command("stop", {}))["success"]
    plugin.connect.assert_awaited_once()


@pytest.mark.parametrize("content", [
    "",
    '{"pump": [], "stepper": "boardnet", "valves": "auto"}',
    '{"pump": {}, "stepper": "boardnet", "valves": "auto"}',
])
@pytest.mark.asyncio
async def test_malformed_settings_return_service_error_and_block_motion(content):
    store.config_path().write_text(content)
    with pytest.raises(HTTPException) as error:
        await api.get_sources()
    assert error.value.status_code == 503
    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="http"))
    plugin._execute_boardnet_command = AsyncMock(return_value={"success": True})
    result = await plugin.execute_command("set_speed", {"power_pct": 50})
    assert result["success"] is False
    plugin._execute_boardnet_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_displaynet_pump_selection_and_routing(monkeypatch):
    idle = AsyncMock()
    monkeypatch.setattr(api, "ensure_idle", idle)
    initial = await api.get_sources()
    selected = {**initial["sources"], "pump": "displaynet"}
    saved = await api.update_sources(api.ControlSourceUpdate(sources=selected, revision=initial["revision"]))
    assert saved["sources"]["pump"] == "displaynet"

    plugin = MotorPlugin(PluginConfig(plugin_id="motor-dri0050", connection_type="http", connection_params={"base_url": "http://localhost:8203"}))
    mock_displaynet = AsyncMock(return_value={"success": True, "node": "displaynet"})
    monkeypatch.setattr(store, "_execute_displaynet_command", mock_displaynet)

    res = await plugin.execute_command("set_speed", {"power_pct": 50})
    assert res["node"] == "displaynet"
    mock_displaynet.assert_awaited_once_with("motor-dri0050", "set_speed", {"power_pct": 50})

    mock_displaynet.reset_mock()
    res_stop = await plugin.execute_command("stop", {})
    assert res_stop["node"] == "displaynet"
    mock_displaynet.assert_awaited_once_with("motor-dri0050", "stop", {})


@pytest.mark.parametrize("data,allowed", [
    ({"connected": True, "enabled": False, "duty_raw": 0, "duty_percent": 0.0}, True),
    ({"connected": True, "enabled": True, "duty_raw": 100}, False),
    ({"connected": True, "enabled": False, "duty_raw": 50}, False),
    ({"connected": False}, False),
])
@pytest.mark.asyncio
async def test_displaynet_ensure_idle(monkeypatch, data, allowed):
    from oqlos.api import hardware_gateway
    gateway = SimpleNamespace(is_real=True)
    monkeypatch.setattr(hardware_gateway, "get_hardware_gateway", lambda: gateway)

    mock_displaynet = AsyncMock(return_value={
        "success": data.get("connected") is True,
        "data": data,
    })
    monkeypatch.setattr(store, "_execute_displaynet_command", mock_displaynet)

    if allowed:
        await api.ensure_idle("pump", {"displaynet"})
    else:
        with pytest.raises(HTTPException):
            await api.ensure_idle("pump", {"displaynet"})


@pytest.mark.asyncio
async def test_displaynet_stepper_selection_and_routing(monkeypatch):
    from oqlos.hardware.plugins.lung import LungPlugin
    idle = AsyncMock()
    monkeypatch.setattr(api, "ensure_idle", idle)
    initial = await api.get_sources()
    selected = {**initial["sources"], "stepper": "displaynet"}
    saved = await api.update_sources(api.ControlSourceUpdate(sources=selected, revision=initial["revision"]))
    assert saved["sources"]["stepper"] == "displaynet"

    plugin = LungPlugin(PluginConfig(plugin_id="motor-tic249", connection_type="http", connection_params={"base_url": "http://localhost:8205"}))
    mock_displaynet = AsyncMock(return_value={"success": True, "node": "displaynet"})
    monkeypatch.setattr(store, "_execute_displaynet_command", mock_displaynet)

    res = await plugin.execute_command("move", {"position": 500})
    assert res["node"] == "displaynet"
    mock_displaynet.assert_awaited_once_with("motor-tic249", "move", {"position": 500})

    mock_displaynet.reset_mock()
    res_stop = await plugin.execute_command("stop", {})
    assert res_stop["node"] == "displaynet"
    mock_displaynet.assert_awaited_once_with("motor-tic249", "stop", {})


