"""ADC sensor id normalization (public Vn vs OqlOS aiNN)."""

from __future__ import annotations

import re
from typing import Any

# Logical OQL / scenario names → usb-adc-stack channels (BoardNet).
# Underscore and hyphen forms are normalized before lookup.
_LOGICAL_ADC_ALIASES: dict[str, str] = {
    "cisnienie": "ai01",
    "cisnienie-maski": "ai01",
    "cisnienie-lp": "ai01",
    "cisnienie-nc": "ai01",
    "nadcisnienie": "ai01",
    "nc-sensor": "ai01",
    "pressure": "ai01",
    "cn": "ai01",
    "cisnienie-sc": "ai02",
    "sc-sensor": "ai02",
    "cisnienie-wc": "ai03",
    "wc-sensor": "ai03",
    "cw": "ai03",
}


def _normalize_sensor_token(raw_sensor_id: Any) -> str:
    text = str(raw_sensor_id or "v1").strip().lower()
    # ł is not stripped by NFD; keep parity with connect-scenario normalizeToken.
    text = text.replace("ł", "l").replace("Ł", "l")
    try:
        import unicodedata

        text = "".join(
            ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn"
        )
    except Exception:
        pass
    text = text.replace(" ", "-").replace("_", "-")
    # VAL 'PI1.min' / window aggregates — resolve to the base channel.
    if "." in text:
        base, _, suffix = text.rpartition(".")
        if suffix in {"min", "max", "avg", "mean", "median", "rms"} or (
            suffix.startswith("p") and suffix[1:].isdigit()
        ):
            text = base or text
    return text


def adc_sensor_alias(raw_sensor_id: Any = "v1") -> tuple[str, str]:
    sensor_id = _normalize_sensor_token(raw_sensor_id)

    def _alias(channel: int, public_prefix: str = "v") -> tuple[str, str]:
        if 1 <= channel <= 8:
            return f"{public_prefix}{channel}", f"ai{channel:02d}"
        return sensor_id, sensor_id

    logical = _LOGICAL_ADC_ALIASES.get(sensor_id)
    if logical:
        channel = int(logical[2:])
        return _alias(channel, "v")

    if sensor_id.startswith("v") and sensor_id[1:].isdigit():
        return _alias(int(sensor_id[1:]), "v")
    if sensor_id.startswith("vi") and sensor_id[2:].isdigit():
        return _alias(int(sensor_id[2:]), "vi")
    if sensor_id.startswith("pi") and sensor_id[2:].isdigit():
        return _alias(int(sensor_id[2:]), "pi")
    if sensor_id.startswith("ai") and sensor_id[2:].isdigit():
        return _alias(int(sensor_id[2:]), "v")
    return sensor_id, sensor_id


_ADC_MAX_CHANNEL = 8


def _channel_alias_names(channel_index: int) -> set[str]:
    """Every spelling of one physical ADC input (0-based channel index).

    Only channel spellings belong here. Logical names such as ``cisnienie`` or
    ``pressure`` stay under the caller's control: a scenario override or a CLI
    ``--sensor`` value must not be overwritten by the firmware refresh.
    """
    number = channel_index + 1
    return {
        f"ai{number:02d}",
        f"AI{number:02d}",
        f"ai{number}",
        f"AI{number}",
        f"pi{number}",
        f"PI{number}",
        f"v{number}",
        f"V{number}",
        f"vi{number}",
        f"VI{number}",
        f"ip{number}",
        f"IP{number}",
    }


def adc_sensor_aliases(raw_sensor_id: Any = "v1") -> set[str]:
    """Every name that resolves to the same ADC channel as *raw_sensor_id*.

    Scenarios, the HUI panels and the backend do not share one spelling
    (``AI01``, ``ai01``, ``PI1``, ``v1`` …). A calibrated reading has to be
    visible under every spelling: a consumer waiting on ``PI1`` must see the
    refresh of ``AI01``, otherwise the wait polls a value that never moves.
    """
    public_sensor_id, oqlos_sensor_id = adc_sensor_alias(raw_sensor_id)
    match = re.fullmatch(r"ai(\d{2})", oqlos_sensor_id)
    if match is None:
        return {str(raw_sensor_id), public_sensor_id, oqlos_sensor_id}
    channel_index = int(match.group(1)) - 1
    if not 0 <= channel_index < _ADC_MAX_CHANNEL:
        return {str(raw_sensor_id), public_sensor_id, oqlos_sensor_id}
    return _channel_alias_names(channel_index) | {public_sensor_id, oqlos_sensor_id}


def normalize_adc_read_result(result: Any, requested_sensor_id: Any = "v1") -> Any:
    public_sensor_id, oqlos_sensor_id = adc_sensor_alias(requested_sensor_id)
    if not isinstance(result, dict):
        return result
    normalized = dict(result)
    normalized["sensor_id"] = public_sensor_id
    if public_sensor_id != oqlos_sensor_id:
        normalized["source_sensor_id"] = oqlos_sensor_id
    return normalized


def normalize_adc_read_all_result(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    normalized = dict(result)
    data = normalized.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("channels"), dict):
        return normalized

    source_channels = data["channels"]
    public_channels: dict[str, Any] = {}
    for source_sensor_id, reading in source_channels.items():
        public_sensor_id, oqlos_sensor_id = adc_sensor_alias(source_sensor_id)
        if isinstance(reading, dict):
            public_reading = dict(reading)
            public_reading["sensor_id"] = public_sensor_id
            if public_sensor_id != oqlos_sensor_id:
                public_reading["source_sensor_id"] = oqlos_sensor_id
        else:
            public_reading = reading
        public_channels[public_sensor_id] = public_reading

    normalized["data"] = {
        **data,
        "channels": public_channels,
        "source_channels": source_channels,
    }
    return normalized
