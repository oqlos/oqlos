"""Locate the Tic249 lung endpoint — node name or address, in one place.

The lung motor can hang off any host: this box over USB (a ``hw-tic249`` sidecar
or the serial device itself), StackNet, a Raspberry Pi, or a remote panel. Every
consumer used to resolve that independently, with its own env name, its own
hard-coded port and its own default, so a rig rebuilt on different hardware
needed code edits instead of configuration.

This module is the single resolver. One knob accepts either an identifier or an
address, and both are equally valid:

======================  =====================================================
value                   resolved to
======================  =====================================================
``displaynet``          ``http://displaynet:8205`` (sidecar on that node)
``displaynet:9000``     ``http://displaynet:9000``
``192.168.188.243``     ``http://192.168.188.243:8205``
``http://10.0.0.5:8205``  used verbatim
``usb``                 local USB, auto-detected selector
``usb://serial-number=E663B035974F792A``  local USB, pinned device
``/dev/serial/by-id/usb-Pololu...``       local USB, pinned port
======================  =====================================================

Precedence (first non-empty wins)::

    OQLOS_LUNG_MOTOR_URL, LUNG_MOTOR_URL,
    STACKNET_TIC249_SIDECAR_URL, TIC249_SIDECAR_URL

When none is set, an optional node selector is used instead
(``OQLOS_LUNG_MOTOR_NODE``, ``OQLOS_HARDWARE_NODE``, ``HARDWARE_NODE``), and
finally the loopback default ``http://127.0.0.1:8205``. ``OQLOS_LUNG_MOTOR_PORT``
overrides the sidecar port used for bare node names.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

DEFAULT_SIDECAR_PORT = 8205
DEFAULT_BASE_URL = f"http://127.0.0.1:{DEFAULT_SIDECAR_PORT}"

URL_ENV_KEYS: tuple[str, ...] = (
    "OQLOS_LUNG_MOTOR_URL",
    "LUNG_MOTOR_URL",
    "STACKNET_TIC249_SIDECAR_URL",
    "TIC249_SIDECAR_URL",
)
NODE_ENV_KEYS: tuple[str, ...] = (
    "OQLOS_LUNG_MOTOR_NODE",
    "OQLOS_HARDWARE_NODE",
    "HARDWARE_NODE",
)
PORT_ENV_KEYS: tuple[str, ...] = ("OQLOS_LUNG_MOTOR_PORT", "LUNG_MOTOR_PORT")


@dataclass(frozen=True)
class LungEndpoint:
    """Resolved location of the lung motor."""

    connection_type: str
    base_url: str | None = None
    serial_port: str | None = None
    serial_number: str | None = None
    source: str = "default"

    @property
    def is_usb(self) -> bool:
        return self.connection_type == "usb"

    def describe(self) -> str:
        if self.is_usb:
            detail = self.serial_port or (
                f"serial-number={self.serial_number}" if self.serial_number else "auto"
            )
            return f"usb ({detail}) from {self.source}"
        return f"{self.base_url} from {self.source}"

    def connection_params(self) -> dict[str, str]:
        """Parameters the ``motor-tic249`` plugin expects for this endpoint."""
        if self.is_usb:
            params: dict[str, str] = {}
            if self.serial_port:
                params["serial_port"] = self.serial_port
            if self.serial_number:
                params["serial_number"] = self.serial_number
            return params
        return {"base_url": self.base_url or DEFAULT_BASE_URL}


def _first_env(env: Mapping[str, str], keys: tuple[str, ...]) -> tuple[str, str] | None:
    for key in keys:
        raw = str(env.get(key, "") or "").strip()
        if raw:
            return key, raw
    return None


def _sidecar_port(env: Mapping[str, str]) -> int:
    found = _first_env(env, PORT_ENV_KEYS)
    if found is None:
        return DEFAULT_SIDECAR_PORT
    name, raw = found
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"invalid {name}={raw!r}: expected a port number") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"invalid {name}={raw!r}: port out of range")
    return port


def _http_endpoint(raw: str, source: str, port: int) -> LungEndpoint:
    if "://" in raw and not raw.lower().startswith(("http://", "https://")):
        raise ValueError(
            f"unsupported scheme in {source}={raw!r}: use http(s)://, a host name, "
            "a host:port pair, or usb"
        )
    base_url = raw.rstrip("/")
    if "://" not in base_url:
        # Bare node name or host:port — naming the node is the simple deployment.
        base_url = f"http://{base_url}"
    parts = urlsplit(base_url)
    if not parts.hostname:
        raise ValueError(f"invalid {source}={raw!r}: missing host")
    if parts.port is None:
        base_url = f"{parts.scheme}://{parts.netloc}:{port}"
    return LungEndpoint(connection_type="http", base_url=base_url, source=source)


def _usb_endpoint(raw: str, source: str) -> LungEndpoint:
    """Parse a local-USB selector: ``usb``, ``/dev/...`` or ``usb://key=value``."""
    spec = raw.strip()
    for prefix in ("usb://", "serial://", "usb:", "serial:"):
        if spec.lower().startswith(prefix):
            spec = spec[len(prefix):].strip()
            break
    if not spec or spec.lower() in {"usb", "serial"}:
        return LungEndpoint(connection_type="usb", source=source)
    if spec.startswith("/dev/"):
        return LungEndpoint(connection_type="usb", serial_port=spec, source=source)
    if "=" in spec:
        key, _, value = spec.partition("=")
        key = key.strip().lower()
        value = value.strip() or None
        if key in {"serial-number", "serial"}:
            return LungEndpoint(
                connection_type="usb", serial_number=value, source=source
            )
        if key in {"serial-port", "port"}:
            return LungEndpoint(connection_type="usb", serial_port=value, source=source)
        raise ValueError(
            f"invalid {source}={raw!r}: expected usb, usb://serial-number=..., "
            "usb://serial-port=/dev/... or a /dev/by-id path"
        )
    return LungEndpoint(connection_type="usb", serial_port=spec, source=source)


def resolve_lung_endpoint(env: Mapping[str, str] | None = None) -> LungEndpoint:
    """Resolve where the lung motor lives.

    Never raises because a value is missing — a rig with no configuration keeps
    working against the loopback sidecar, exactly as before.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    port = _sidecar_port(environ)
    configured = _first_env(environ, URL_ENV_KEYS)
    if configured is not None:
        name, raw = configured
        lowered = raw.lower()
        if lowered in {"usb", "usb://", "serial", "serial://"} or lowered.startswith(
            ("usb:", "serial:", "/dev/")
        ):
            return _usb_endpoint(raw, name)
        return _http_endpoint(raw, name, port)

    node = _first_env(environ, NODE_ENV_KEYS)
    if node is not None:
        name, raw = node
        return _http_endpoint(raw, name, port)

    return LungEndpoint(connection_type="http", base_url=DEFAULT_BASE_URL)


def lung_base_url(env: Mapping[str, str] | None = None) -> str:
    """HTTP base URL of the lung sidecar.

    Raises :class:`ValueError` when the endpoint is configured as local USB:
    callers that speak HTTP cannot use a serial device, and silently falling back
    to loopback would hide the misconfiguration.
    """
    endpoint = resolve_lung_endpoint(env)
    if endpoint.is_usb:
        raise ValueError(
            "lung endpoint is configured as USB "
            f"({endpoint.describe()}); HTTP callers need a sidecar address"
        )
    return endpoint.base_url or DEFAULT_BASE_URL
