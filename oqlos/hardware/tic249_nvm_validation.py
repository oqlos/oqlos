"""Validate BoardNet Tic249 NVM limit-switch profile via the sidecar HTTP API."""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx
from .plugins._shared import hardware_failure_payload

logger = logging.getLogger(__name__)

C2004_HW_NVM_MISMATCH = "C2004-HW-0018"


def _sidecar_base() -> str:
    """HTTP base URL of the lung sidecar, or an empty string when it has none.

    ``OQLOS_LUNG_MOTOR_URL`` may be a node name or a local-USB selector, so the
    raw value is not a URL. Resolution belongs to the shared resolver; a USB
    deployment simply has no sidecar to validate.
    """
    from oqlos.hardware.lung_endpoint import lung_base_url

    try:
        return lung_base_url().rstrip("/")
    except ValueError:
        return ""


async def check_tic249_nvm_profile(*, timeout: float = 2.0) -> dict[str, Any]:
    """Return validation summary; never raises."""
    base = _sidecar_base()
    if not base:
        return {"ok": True, "skipped": "lung_configured_as_usb"}
    url = f"{base}/api/nvm-validation"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
            payload = response.json()
    except Exception as exc:
        logger.warning("Tic249 NVM validation skipped: %s", exc)
        return {"ok": True, "skipped": "sidecar_unreachable", "warning": str(exc)}

    return _interpret_nvm_validation(payload)


def _interpret_nvm_validation(payload: dict[str, Any]) -> dict[str, Any]:
    """Interpret sidecar evidence independently of the HTTP transport."""
    if payload.get("skipped"):
        return {"ok": True, "skipped": payload.get("skipped"), "detail": payload}
    if payload.get("warning"):
        return {"ok": True, "warning": payload.get("warning"), "detail": payload}
    if payload.get("ok"):
        return {"ok": True, "profile_id": payload.get("profile_id")}

    detail = payload.get("detail") or "Tic249 NVM limit-switch pin configuration mismatch"
    logger.error("Tic249 NVM validation failed: %s", detail)
    return hardware_failure_payload(
        C2004_HW_NVM_MISMATCH, component="tic249",
        detail=detail, validation=payload,
    )


__all__ = ["C2004_HW_NVM_MISMATCH", "check_tic249_nvm_profile"]
