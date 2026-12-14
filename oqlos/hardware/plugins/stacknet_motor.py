"""Adapt StackNet pump and stepper commands to the unified OQL HTTP contract.

StackNet firmware serves reads on GET /api/v1/oql/status and all commands on
POST /api/v1/oql using {"command": ..., "params": ...} with MaskAuth Bearer
capabilities (or optional X-OQL-Token) plus correlation/idempotency headers.
Legacy REST paths (/api/v1/dri0050, /api/v1/motor) return 404 and are treated
as configuration errors rather than generic connection/authorization errors.
"""
from __future__ import annotations

import math
import os
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ._m5_core_http import CoreS3HttpClient, build_maskauth_client_from_env

OQL_STATUS_PATH = "/api/v1/oql/status"
OQL_COMMAND_PATH = "/api/v1/oql"
LEGACY_PATHS = {"pump": "/api/v1/dri0050", "stepper": "/api/v1/motor"}
PATHS = {"pump": OQL_COMMAND_PATH, "stepper": OQL_COMMAND_PATH}


class StackNetConfigurationError(ValueError):
    """Raised when StackNet reports HTTP 404 from an unsupported or legacy endpoint."""


def web_base(url: str) -> str:
    """Normalize StackNet OQL base URL while preserving explicit ports such as :8080."""
    parsed = urlsplit(url)
    host = parsed.hostname or "stacknet.local"
    base_path = parsed.path.rstrip("/")
    if parsed.port:
        return f"{parsed.scheme or 'http'}://{host}:{parsed.port}{base_path}"
    return f"{parsed.scheme or 'http'}://{host}{base_path}"


def _normalize_oql_payload(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if "command" in body:
        command = str(body["command"])
        raw_params = body.get("params")
        params = dict(raw_params) if isinstance(raw_params, dict) else {}
        return command, params
    action = str(body.get("action", "")).strip()
    if not action:
        raise ValueError("Polecenie StackNet wymaga pola command lub action.")
    params = {k: v for k, v in body.items() if k != "action"}
    return action, params


def _build_write_headers(command: str, params: dict[str, Any], token: str, timeout: float = 5.0) -> dict[str, str]:
    cap_client = build_maskauth_client_from_env(timeout=timeout)
    if not token and cap_client is None:
        raise ValueError("Brak poświadczeń sterowania silnikiem StackNet (STACKNET_OQL_TOKEN lub MaskAuth).")
    headers: dict[str, str] = {
        "Accept": "application/json",
        "X-Correlation-ID": f"boardnet-{uuid4()}",
        "Idempotency-Key": str(uuid4()),
    }
    if token:
        headers["X-OQL-Token"] = token
    if cap_client is not None:
        capability, resource = CoreS3HttpClient._authorization_scope(command, params)
        headers["Authorization"] = f"Bearer {cap_client.token(capability, resource)}"
    return headers


def _unwrap_response(payload: Any, is_write: bool) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("StackNet zwrócił nieprawidłową odpowiedź JSON.")
    if payload.get("error") or payload.get("ok") is False or payload.get("connected") is False:
        raise ValueError("StackNet nie potwierdził dostępności urządzenia lub wykonania polecenia.")
    if "success" in payload:
        if payload.get("success") is not True:
            raise ValueError("StackNet nie potwierdził wykonania polecenia.")
        inner = payload.get("data")
        return dict(inner) if isinstance(inner, dict) else dict(payload)
    if is_write and payload.get("ok") is False:
        raise ValueError("StackNet nie potwierdził wykonania polecenia.")
    return payload


async def request(device: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    token = os.environ.get("STACKNET_OQL_TOKEN", "").strip()
    raw_url = os.environ.get("STACKNET_MOTOR_URL") or os.environ.get(
        "STACKNET_RUNTIME_URL", "http://stacknet.local:8080"
    )
    base = web_base(raw_url.rstrip("/"))
    if any(base.endswith(legacy) for legacy in LEGACY_PATHS.values()):
        raise StackNetConfigurationError(
            "Błąd konfiguracji StackNet: przestarzały punkt końcowy REST (/api/v1/dri0050, /api/v1/motor); "
            "wymagany jest adres bazowy serwujący POST /api/v1/oql."
        )

    is_write = body is not None
    if is_write:
        command, params = _normalize_oql_payload(body)
        headers = _build_write_headers(command, params, token)
        method = "POST"
        target_url = f"{base}{OQL_COMMAND_PATH}"
        request_kwargs: dict[str, Any] = {"headers": headers, "json": {"command": command, "params": params}}
    else:
        headers = {"Accept": "application/json"}
        if token:
            headers["X-OQL-Token"] = token
        method = "GET"
        target_url = f"{base}{OQL_STATUS_PATH}"
        request_kwargs = {"headers": headers}

    async with httpx.AsyncClient(timeout=5.0) as client:
        response = await client.request(method, target_url, **request_kwargs)
        if response.status_code == 404:
            raise StackNetConfigurationError(
                f"Błąd konfiguracji StackNet (HTTP 404 na {target_url}): firmware nie udostępnia tej ścieżki "
                "(obsługiwane: GET /api/v1/oql/status i POST /api/v1/oql)."
            )
        response.raise_for_status()
        payload = response.json()

    return _unwrap_response(payload, is_write=is_write)


def _extract_pump_fields(data: dict[str, Any]) -> dict[str, Any]:
    pump = data.get("pump") if isinstance(data.get("pump"), dict) else data
    duty_raw = pump.get("duty_raw")
    duty_pct = pump.get("duty_percent")
    if duty_pct is None and isinstance(duty_raw, (int, float)):
        duty_pct = round(duty_raw * 100 / 255, 1)
    return {**data, "power_pct": duty_pct, "pwm_value": duty_raw}


async def status(device: str) -> dict[str, Any]:
    data = await request(device)
    if device == "pump":
        pump = data.get("pump") if isinstance(data.get("pump"), dict) else data
        if pump.get("connected") is False or pump.get("valid") is False:
            raise ValueError("StackNet nie potwierdził połączenia pompy.")
        if pump.get("connected") is not True and pump.get("valid") is not True and data.get("healthy") is not True:
            raise ValueError("StackNet nie potwierdził połączenia urządzenia.")
        return _extract_pump_fields(data)
    tic = data.get("tic") if isinstance(data.get("tic"), dict) else data
    if tic.get("connected") is False or (
        tic.get("connected") is not True and data.get("healthy") is not True
    ):
        raise ValueError("StackNet nie potwierdził połączenia urządzenia.")
    return {**data, "position": tic.get("current_position", data.get("current_position"))}


async def _execute_pump(command: str, params: dict[str, Any]) -> dict[str, Any]:
    # Accept generic "set" command as an alias of "set_speed" for pump control.
    if command == "set":
        command = "set_speed"
    if command == "stop":
        data = await request("pump", {"command": "pump_stop", "params": {}})
        return {**data, **_extract_pump_fields({**data, "duty_raw": data.get("duty_raw", 0), "duty_percent": data.get("duty_percent", 0.0)})}
    if command == "set_speed":
        power = params.get("power_pct", params.get("powerPct", 0))
        if isinstance(power, bool):
            raise ValueError("Moc pompy musi być liczbą 0–100%.")
        power = float(power)
        if not math.isfinite(power) or not 0 <= power <= 100:
            raise ValueError("Moc pompy musi mieścić się w zakresie 0–100%.")
        if power == 0:
            data = await request("pump", {"command": "pump_stop", "params": {}})
            return {**data, "power_pct": 0.0, "pwm_value": 0}
        duty_raw = max(1, round(power * 255 / 100))
        lease_id = f"oqlos-pump-{uuid4().hex[:12]}"
        await request("pump", {"command": "lease_acquire", "params": {"lease_id": lease_id, "ttl_ms": 3000}})
        try:
            data = await request("pump", {"command": "pump_run", "params": {"duty_raw": duty_raw, "lease_id": lease_id}})
        except (httpx.HTTPError, ValueError):
            await request("pump", {"command": "pump_stop", "params": {}})
            raise
        pump = data.get("pump") if isinstance(data.get("pump"), dict) else data
        actual_duty = pump.get("duty_raw", duty_raw)
        actual_pct = pump.get("duty_percent", power)
        return {**data, "power_pct": actual_pct, "pwm_value": actual_duty}
    raise ValueError("Polecenie pompy nie jest obsługiwane przez StackNet.")


async def execute(device: str, command: str, params: dict[str, Any]) -> dict[str, Any]:
    try:
        if command == "status":
            return {"success": True, "data": await status(device)}
        if device == "pump":
            return {"success": True, "data": await _execute_pump(command, params)}
        if command == "stop":
            if params.get("stop_mode") == "reach_limit" or params.get("stop_at_limit"):
                raise ValueError("StackNet obsługuje zatrzymanie natychmiastowe; dojazd do krańcówki wymaga BoardNet.")
            await request(device, {"action": "halt"})
            data = await request(device, {"action": "deenergize"})
            data = {**data, "stopped": True, "energized": False}
        elif command == "energize":
            enable = params.get("enable", True)
            if type(enable) is not bool:
                raise ValueError("enable musi być wartością logiczną.")
            data = await request(device, {"action": "energize" if enable else "deenergize"})
            data = {**data, "energized": enable}
        elif command == "move":
            position = params.get("position", 0)
            if type(position) is not int or not -(2**31) <= position < 2**31:
                raise ValueError("Pozycja silnika musi być 32-bitową liczbą całkowitą.")
            if "speed" in params:
                raise ValueError("StackNet używa prędkości zapisanej w Tic; zmiana prędkości ruchu wymaga BoardNet.")
            data = await request(device, {"action": "set_target_position", "position": position})
            data = {**data, "position": position}
        elif command in {"arm", "bounded_move"}:
            # The bounded motion engine de-energizes, energizes, exits safe
            # start and only then moves — the legacy energize/set_target
            # actions never clear a safe-start violation.
            body: dict[str, Any] = {"action": command}
            if command == "bounded_move":
                offset = params.get("offset")
                if type(offset) is not int or not -10000 <= offset <= 10000 or offset == 0:
                    raise ValueError("Offset bounded_move musi być niezerową liczbą z zakresu ±10000 kroków.")
                speed = params.get("speed")
                if type(speed) is not int or not 1 <= speed <= 10000:
                    raise ValueError("Prędkość bounded_move musi wynosić 1–10000 kroków/s.")
                body.update({"offset": offset, "speed": speed})
            data = await request(device, body)
            data = {**data, "motion": command}
        else:
            raise ValueError("StackNet nie obsługuje cykli sztucznego płuca ani sekwencji skoków. Wybierz BoardNet.")
        return {"success": True, "data": data}
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        message = str(exc) if not isinstance(exc, httpx.HTTPError) else "Błąd połączenia lub autoryzacji silnika StackNet."
        return {"success": False, "error": message}
