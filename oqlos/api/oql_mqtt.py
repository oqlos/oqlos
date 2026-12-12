"""
oqlos.api.oql_mqtt — HTTP/WS surface for the OQL-over-MQTT transport.

Exposes ``POST /api/v1/oql/execute`` and ``WS /ws/oql`` (mounted in
``oqlos.api.main``). Both dispatch OQL through a process-global
:class:`~oqlos.hardware.transport.mqtt_oql_bridge.OqlMqttController` that is
created in the app lifespan when ``OQLOS_OQL_TRANSPORT_ROLE`` selects a
controller. When no controller is configured the endpoints return 503.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from oqlos.errors import OqlosError
from oqlos.errors.c2004_catalog_generated import CATALOG
from oqlos.errors.fastapi_integration import correlation_id_for_request
from oqlos.hardware.transport.mqtt_oql_bridge import OqlMqttController
from oqlos.hardware.transport.mqtt_protocol import OqlResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/oql", tags=["oql"])

_controller: OqlMqttController | None = None


def set_oql_controller(controller: OqlMqttController | None) -> None:
    """Install (or clear) the process-global controller used by the routes."""
    global _controller
    _controller = controller


def get_oql_controller() -> OqlMqttController | None:
    return _controller


class OqlExecuteRequest(BaseModel):
    oql: str
    kind: str = "command"  # "command" | "script" | "manage" | "ping"
    mode: str = "execute"
    node_id: str | None = None  # reserved for multi-node routing
    sensors: dict[str, float] | None = None
    args: dict[str, Any] | None = None  # parameters when kind == "manage"
    skip_waits: bool = False
    timeout_ms: int | None = Field(default=None, ge=1)


class OqlManageRequest(BaseModel):
    verb: str
    args: dict[str, Any] | None = None
    timeout_ms: int | None = Field(default=None, ge=1)


class OqlExecuteResponse(BaseModel):
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    node_id: str = ""
    correlation_id: str


def _safe_remote_label(value: object, fallback: str) -> str:
    label = str(value or "").strip()
    return label[:128] if label else fallback


_MAX_REMOTE_DIAGNOSTICS = 5
_MAX_REMOTE_DIAGNOSTIC_CHARS = 200
_DOCUMENT_HEADERS = ("VERSION:", "SCENARIO:", "DEVICE_TYPE:", "GOAL:")
_HINT_DOCUMENT_NEEDS_SCRIPT = (
    "Multi-line OQL documents require kind='script'; kind='command' accepts a "
    "single command."
)


def _safe_remote_diagnostics(result: object) -> list[str]:
    """Return sanitized interpreter diagnostics from a remote result payload.

    ``result["errors"]`` holds parse/validation messages produced by the remote
    interpreter. They are client-facing by design, so they can be forwarded — the
    raw :attr:`OqlResponse.error` (exception text) never is.
    """
    if not isinstance(result, dict):
        return []
    raw = result.get("errors")
    if not isinstance(raw, (list, tuple)):
        return []
    diagnostics: list[str] = []
    for item in raw[:_MAX_REMOTE_DIAGNOSTICS]:
        text = " ".join(str(item).split())
        if text:
            diagnostics.append(text[:_MAX_REMOTE_DIAGNOSTIC_CHARS])
    return diagnostics


def _document_hint(diagnostics: list[str], request_kind: str | None) -> str | None:
    """Explain a document sent to the single-command path, when that is the cause."""
    if (request_kind or "command") == "script":
        return None
    if any(header in item for item in diagnostics for header in _DOCUMENT_HEADERS):
        return _HINT_DOCUMENT_NEEDS_SCRIPT
    return None


def raise_remote_oql_failure(
    resp: OqlResponse,
    *,
    correlation_id: str,
    operation_id: str,
    request_kind: str | None = None,
) -> None:
    diagnostics = _safe_remote_diagnostics(resp.result)
    if resp.error_code in CATALOG:
        public_code = resp.error_code
    elif diagnostics:
        # A failed parse is a client error, even if the agent omits ``error_code``.
        public_code = "C2004-DATA-0004"
    else:
        public_code = "C2004-SYS-0000"
    entry = CATALOG[public_code]
    node_id = _safe_remote_label(resp.node_id, "configured-node")
    context: dict[str, Any] = {
        "architecture": _safe_remote_label(resp.architecture, "SOA"),
        "layer": _safe_remote_label(resp.layer, "firmware"),
        "component": _safe_remote_label(resp.component, "oql-mqtt-agent"),
        "stage": _safe_remote_label(resp.stage, "mqtt.response"),
        "problem_source": "upstream",
        "operation_id": operation_id,
        "upstream_target": f"mqtt-node://{node_id}/oql",
        "node_id": node_id,
    }
    if diagnostics:
        context["remote_errors"] = diagnostics
        hint = resp.result.get("hint") if isinstance(resp.result, dict) else None
        hint_text = " ".join(hint.split()) if isinstance(hint, str) else ""
        hint_text = hint_text or (_document_hint(diagnostics, request_kind) or "")
        if hint_text:
            context["hint"] = hint_text[:_MAX_REMOTE_DIAGNOSTIC_CHARS]
    raise OqlosError(
        code="remote_oql_execution_failed",
        public_code=public_code,
        status_code=entry.http_status,
        message=entry.message,
        correlation_id=correlation_id,
        detail=context,
    )


@router.post("/execute", response_model=OqlExecuteResponse)
async def execute_oql(
    req: OqlExecuteRequest, request: Request, response: Response
) -> OqlExecuteResponse:
    correlation_id = correlation_id_for_request(request)
    if _controller is None:
        raise OqlosError(
            code="api_oql_transport_disabled",
            status_code=503,
            correlation_id=correlation_id,
        )
    timeout = (req.timeout_ms / 1000.0) if req.timeout_ms else None
    resp = await _controller.execute(
        req.oql,
        kind=req.kind,
        mode=req.mode,
        sensors=req.sensors,
        args=req.args,
        skip_waits=req.skip_waits,
        timeout=timeout,
        source="api",
        correlation_id=correlation_id,
    )
    if not resp.ok:
        raise_remote_oql_failure(
            resp,
            correlation_id=correlation_id,
            operation_id="oql.execute",
            request_kind=req.kind,
        )
    response.headers["X-Correlation-ID"] = correlation_id
    return OqlExecuteResponse(
        ok=True,
        result=resp.result,
        error=None,
        node_id=resp.node_id,
        correlation_id=correlation_id,
    )


@router.post("/manage", response_model=OqlExecuteResponse)
async def manage_hardware(
    req: OqlManageRequest, request: Request, response: Response
) -> OqlExecuteResponse:
    """Run a remote management/diagnostic verb over MQTT.

    Verbs: identify, health, diagnose, diagnosis, recover, stack-snapshot,
    waveshare-diagnose, wizard-plan, wizard-probe, wizard-program, valve, pump,
    sensor, lung, lung-stop, lung-disable, rtc-status, rtc-command, temperature.
    """
    correlation_id = correlation_id_for_request(request)
    if _controller is None:
        raise OqlosError(
            code="api_oql_transport_disabled",
            status_code=503,
            correlation_id=correlation_id,
        )
    timeout = (req.timeout_ms / 1000.0) if req.timeout_ms else None
    resp = await _controller.manage(
        req.verb,
        req.args,
        timeout=timeout,
        correlation_id=correlation_id,
    )
    if not resp.ok:
        raise_remote_oql_failure(
            resp,
            correlation_id=correlation_id,
            operation_id="oql.manage",
        )
    response.headers["X-Correlation-ID"] = correlation_id
    return OqlExecuteResponse(
        ok=True,
        result=resp.result,
        error=None,
        node_id=resp.node_id,
        correlation_id=correlation_id,
    )


@router.websocket("/ws")
async def oql_ws(websocket: WebSocket) -> None:
    """Bidirectional OQL channel: client sends OQL frames, receives results.

    Inbound frame: ``{"oql": "...", "kind": "command", "mode": "execute"}``.
    Outbound: the execute result, plus a live ``{"event": ...}`` stream from the
    remote agent.
    """
    await websocket.accept()
    if _controller is None:
        await websocket.send_json({"error": "OQL MQTT transport is disabled (role=off)"})
        await websocket.close(code=1011)
        return

    event_queue = _controller.subscribe_events()
    pump_task = asyncio.create_task(_pump_events(websocket, event_queue))
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"error": "invalid JSON"})
                continue
            oql = msg.get("oql")
            if not oql:
                await websocket.send_json({"error": "missing 'oql'"})
                continue
            resp = await _controller.execute(
                oql,
                kind=msg.get("kind", "command"),
                mode=msg.get("mode", "execute"),
                sensors=msg.get("sensors"),
                skip_waits=bool(msg.get("skip_waits", False)),
                source="ws",
            )
            await websocket.send_json(
                {"ok": resp.ok, "result": resp.result, "error": resp.error, "node_id": resp.node_id}
            )
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        _controller.unsubscribe_events(event_queue)


async def _pump_events(websocket: WebSocket, queue: asyncio.Queue) -> None:
    try:
        while True:
            event = await queue.get()
            await websocket.send_json({"event": event})
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:  # pragma: no cover - defensive
        logger.debug("OQL ws event pump stopped", exc_info=True)
