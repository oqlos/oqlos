"""
OQL parser (v3–v6 compatibility) — flat, quote-free syntax.

Design (see docs/oql-spec.md):
  * 12 base commands:
      SET, GET (alias READ), WAIT, SAVE, CHECK, MIN, MAX,
      SAMPLE, LOG, ERROR, CALL, INCLUDE
  * Canonical v6 runnable block headers: ``TASK:`` and ``TEST_STEP:``.
    Canonical v5 block headers remain ``TASK:``, ``CONFIG:``, ``MACRO:``
    (``GOAL`` remains a v3/v4 compatibility spelling).
  * Metadata header lines: ``SCENARIO: ...``, ``DEVICE: ...``, ``DESCRIPTION: ...``
    (uppercase key before colon, free text after).
  * Identifiers are UTF-8 (Polish characters are fine).
  * Identifiers containing whitespace must be written as ``[two words]``.
  * Quoted strings ``"..."`` or ``'...'`` are only used for LOG/ERROR/INCLUDE
    messages; everything else is token-based (no ``=``, no quoting).
  * Units can contain ``/`` and ``%`` (e.g. ``l/min``, ``%RH``, ``°C``, ``m³/h``).

The parser purposely does NOT implement control flow, variables or macro
expansion — it produces a static AST (``OqlDoc``) which the interpreter
(or an adapter) consumes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .oql_versioning import (
    OQL_VERSION_LEGACY,
    OQL_VERSION_V4,
    OQL_VERSION_V5,
    OQL_VERSION_CURRENT,
    SUPPORTED_OQL_VERSIONS,
    resolve_oql_version,
)

# ── Regex building blocks ─────────────────────────────────────────

#: Numeric literal (int or float, optional sign).
NUM = r"-?\d+(?:[.,]\d+)?"

#: Duration: number optionally glued to a time unit (``3s``, ``500ms``, ``3000``).
DUR_RE = re.compile(rf"^({NUM})(ms|s|m|h)?$")

#: Header of a block. ``TASK:`` and ``TEST_STEP:`` are the canonical v6
#: runnable blocks; all runnable blocks are normalized to the internal GOAL
#: representation retained by adapters and interpreters.
BLOCK_RE = re.compile(r"^(GOAL|TASK|TEST|TEST_STEP|CONFIG|HARDWARE|EVENT|MACRO|FUNC)(?:\s+(.+?))?:\s*$", re.IGNORECASE)

#: Forma zgodności c2004: ``FUNC: nazwa`` (nazwa PO dwukropku, jak we frontendzie
#: ``parseOqlToSteps._startFunc``). Rozpoznawana jako nagłówek bloku FUNC, nie
#: jako metadane. Zawężone do FUNC — ``GOAL: Nazwa`` w dialekcie flat pozostaje
#: błędem (v4+ wymaga nazwy przez ``NAME``).
FUNC_INLINE_NAME_RE = re.compile(r"^FUNC\s*:\s*(.+)$", re.IGNORECASE)

#: Metadata line: ``KEY: value`` (KEY is UPPER_SNAKE).
META_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*:\s*(.+)$", re.IGNORECASE)

#: Inline access grants are interpreted by the editor/store policy layer.  The
#: execution parser deliberately ignores them, just like comments/metadata, so
#: the same OQL source remains valid in the Python and browser runtimes.
GRANT_RE = re.compile(
    r"^(ALLOW|DENY)\s+(role|persona):[A-Za-z0-9_-]+\s+"
    r"(READ|CREATE|UPDATE|DELETE)\s+(\*|[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\s+(?:'[^']*'|\"[^\"]*\"|\*))?\s*$",
    re.IGNORECASE,
)

#: ``CHECK`` clause: ``min <= sensor <= max unit``.
CHECK_RE = re.compile(
    rf"^({NUM})\s*<=\s*(\S+)\s*<=\s*({NUM})(?:\s+(\S+))?$"
)

#: ``IF`` range clause: ``sensor min .. max [unit]``.
IF_RE = re.compile(
    rf"^(\S+)\s+({NUM})\s*\.\.\s*({NUM})(?:\s+(\S+))?$"
)

#: ``IF`` comparison clause (legacy quoted style):
#: ``'param' <op> 'value' [OR 'param2' <op2> 'value2'] [ELSE ...]``.
IF_CMP_RE = re.compile(
    r"^'([^']*)'\s*([<>=≤≥!]+)\s*'([^']*)'"
    r"(?:\s+OR\s+'([^']*)'\s*([<>=≤≥!]+)\s*'([^']*)')?"
    r"(?:\s+ELSE\s+(.+))?$",
    re.IGNORECASE,
)

DELTA_RE = re.compile(r"^([+-]?\d+(?:[\.,]\d+)?)(.*)$")

#: Whitelisted metadata keys.  Unknown ``KEY:`` lines at the top level are
#: still captured in :pyattr:`OqlDoc.meta` but emit a warning.
_KNOWN_META_KEYS = {
    "SCENARIO",
    "DEVICE",
    "DEVICE_TYPE",
    "DEVICE_MODEL",
    "MANUFACTURER",
    "CATEGORY",
    "DESCRIPTION",
    "VERSION",
    "AUTHOR",
    "TAGS",
}


# ── AST node types ───────────────────────────────────────────────


@dataclass
class OqlCmd:
    """A single command line inside a block."""

    cmd: str
    args: dict = field(default_factory=dict)
    line: int = 0
    raw: str = ""

    def __repr__(self) -> str:
        rendered = "  ".join(
            f"{k}={v}" for k, v in self.args.items() if v is not None
        )
        return f"{self.cmd:<8} {rendered}"


@dataclass
class OqlBlock:
    """A named block: runnable block (internal ``GOAL``), ``CONFIG``, or ``MACRO``.

    MACRO blocks store their body as raw command lines in
    :pyattr:`raw_cmds` because the body may reference ``$1``…``$N``
    placeholders that are only resolvable at expansion time.
    """

    type: str  # GOAL | CONFIG | MACRO
    name: str
    cmds: list[OqlCmd] = field(default_factory=list)
    raw_cmds: list[tuple[int, str]] = field(default_factory=list)
    line: int = 0
    # Original source spelling. Runtime-facing ``type`` intentionally remains
    # GOAL for TASK/TEST/TEST_STEP backward compatibility.
    source_type: str = ""


@dataclass
class OqlDoc:
    """Parsed OQL document."""

    meta: dict[str, str] = field(default_factory=dict)
    blocks: list[OqlBlock] = field(default_factory=list)
    includes: list[OqlCmd] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    filename: str = ""
    oql_version: int = OQL_VERSION_LEGACY
    declared_version: int | None = None

    # Convenience helpers ---------------------------------------------------

    def goals(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "GOAL"]

    def configs(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "CONFIG"]

    def macros(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "MACRO"]

    def funcs(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "FUNC"]

    def events(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "EVENT"]

    def hardware(self) -> list[OqlBlock]:
        return [b for b in self.blocks if b.type == "HARDWARE"]


# ── Conversion helpers ───────────────────────────────────────────


def to_num(raw: str) -> float | int:
    """Convert '6.0' → 6.0, '3' → 3, '-10,5' → -10.5 (accepts comma)."""
    value = float(str(raw).replace(",", "."))
    return int(value) if value == int(value) else value


def _compact_duration(token: str) -> str:
    return re.sub(r"\s+", "", str(token or "").strip())


def parse_duration(token: str) -> tuple[float | int, str]:
    """Parse ``3s``, ``500ms``, ``3000`` (bare number defaults to ``ms``)."""
    compact = _compact_duration(token)
    match = DUR_RE.match(compact)
    if not match:
        raise ValueError(f"Nieprawidłowy czas: {token!r}")
    return to_num(match.group(1)), match.group(2) or "ms"


def duration_to_ms(token: str) -> int:
    """Convert a duration token into integer milliseconds."""
    value, unit = parse_duration(token)
    multiplier = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000}[unit]
    return int(value * multiplier)


# ── Tokenizer ────────────────────────────────────────────────────

_ESCAPE_RE = re.compile(r"\\(.)")


def _unescape(text: str) -> str:
    return _ESCAPE_RE.sub(lambda m: m.group(1), text)


def tokenize(rest: str) -> list[str]:
    """Split a command tail into tokens.

    Understands three token shapes:

    * ``"double quoted"`` and ``'single quoted'`` strings (backslash escapes).
    * ``[bracketed identifier with spaces]``.
    * Bare tokens — any run of non-whitespace characters.
    """

    tokens: list[str] = []
    i = 0
    n = len(rest)
    while i < n:
        ch = rest[i]
        if ch.isspace():
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            j = i + 1
            buf: list[str] = []
            while j < n:
                cur = rest[j]
                if cur == "\\" and j + 1 < n:
                    buf.append(rest[j + 1])
                    j += 2
                    continue
                if cur == quote:
                    break
                buf.append(cur)
                j += 1
            if j >= n:
                raise ValueError(f"Niedomknięty cudzysłów w: {rest!r}")
            tokens.append("".join(buf))
            i = j + 1
            continue
        if ch == "[":
            j = rest.find("]", i + 1)
            if j < 0:
                raise ValueError(f"Niedomknięty nawias [] w: {rest!r}")
            tokens.append(_unescape(rest[i + 1 : j]).strip())
            i = j + 1
            continue
        # bare token — run up to whitespace
        j = i
        while j < n and not rest[j].isspace():
            j += 1
        tokens.append(rest[i:j])
        i = j
    return tokens


# ── Command parsers ──────────────────────────────────────────────


def _require(tokens: list[str], minimum: int, cmd: str, ln: int, shape: str) -> None:
    if len(tokens) < minimum:
        raise ValueError(f"{cmd} wymaga: {shape} (linia {ln})")


def _split_value_unit(tokens: list[str]) -> tuple[float | int, Optional[str]]:
    value = to_num(tokens[0])
    unit = tokens[1] if len(tokens) > 1 else None
    return value, unit


def _split_set_value_unit(tokens: list[str]) -> tuple[float | int | str, Optional[str]]:
    try:
        return _split_value_unit(tokens)
    except ValueError:
        return " ".join(tokens), None


# Legacy zapis opóźnienia zachowany dla dokumentów v3/v4. Dokument v5
# dostaje błąd walidacji i musi użyć kanonicznego `TIMER`.
#
# `TIMEOUT` został z niego usunięty: corpus używa `timeout` jako zwykłej
# zmiennej (`SET 'timeout' '20 s'` + `IF 'timer' > 'timeout'`), a alias zjadał
# tę deklarację i wstawiał w jej miejsce pauzę 3–20 s. Ta sama zmiana jest
# w oqlts (packages/oqlts/src/parser.ts, parseSET) — obie strony muszą
# klasyfikować SET identycznie, inaczej parytet corpusu jest czerwony.
_SET_DELAY_ALIASES = {"WAIT", "DELAY", "PAUSE"}


def parse_SET(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 2, "SET", ln, "target value [unit]")
    target = tokens[0]
    if str(target or "").strip().upper() in _SET_DELAY_ALIASES:
        return parse_WAIT(tokens[1:], ln, raw)
    value, unit = _split_set_value_unit(tokens[1:])
    return OqlCmd("SET", {"target": target, "value": value, "unit": unit}, ln, raw)


def _make_single_field_parser(cmd: str, field: str, required_desc: str):
    """Factory: require one token, return OqlCmd(cmd, {field: tokens[0]})."""
    def parser(tokens: list[str], ln: int, raw: str) -> OqlCmd:
        _require(tokens, 1, cmd, ln, required_desc)
        return OqlCmd(cmd, {field: tokens[0]}, ln, raw)
    return parser


parse_GET = _make_single_field_parser("GET", "sensor", "sensor")


def parse_WAIT(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 1, "WAIT", ln, "duration")
    raw_token = " ".join(str(token) for token in tokens).strip()
    value, unit = parse_duration(raw_token)
    ms = duration_to_ms(raw_token)
    return OqlCmd(
        "WAIT",
        {"ms": ms, "value": value, "unit": unit, "raw": raw_token},
        ln,
        raw,
    )


def parse_IF_DELTA(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 3, "IF_DELTA", ln, "sensor duration signed-threshold")
    sensor = tokens[0]
    duration_token = str(tokens[1]).replace(" ", "")
    try:
        window_ms = duration_to_ms(duration_token)
    except ValueError as exc:
        raise ValueError(f"IF_DELTA: {exc}") from exc

    match = DELTA_RE.match(str(tokens[2]).strip())
    if not match:
        raise ValueError(
            f"IF_DELTA wymaga: signed-threshold jak +0.1l/min lub -0.1l/min (linia {ln})"
        )

    signed_value = to_num(match.group(1))
    threshold = abs(float(signed_value))
    operator = ">" if signed_value > 0 else "<" if signed_value < 0 else "="
    unit = match.group(2).strip() or None
    window_seconds = window_ms / 1000.0
    return OqlCmd(
        "IF_DELTA",
        {
            "sensor": sensor,
            "window_ms": window_ms,
            "window_s": window_seconds,
            "operator": operator,
            "threshold": threshold,
            "unit": unit,
        },
        ln,
        raw,
    )


parse_SAVE = _make_single_field_parser("SAVE", "label", "label")


def parse_CHECK(rest: str, ln: int, raw: str) -> OqlCmd:
    match = CHECK_RE.match(rest.strip())
    if not match:
        raise ValueError(
            f"CHECK wymaga: min <= sensor <= max [unit] (linia {ln})"
        )
    return OqlCmd(
        "CHECK",
        {
            "min": to_num(match.group(1)),
            "sensor": match.group(2),
            "max": to_num(match.group(3)),
            "unit": match.group(4),
        },
        ln,
        raw,
    )


#: Bound token: number with optional unit ('-10 mbar', '0.5 l/min', '999999').
_BOUND_RE = re.compile(rf"^({NUM})\s*(.*)$")


def _parse_bound(token: str) -> tuple[float | int | None, str]:
    """'-10 mbar' → (-10, 'mbar'); non-numeric token → (None, '')."""
    match = _BOUND_RE.match(str(token).strip())
    if not match:
        return None, ""
    return to_num(match.group(1)), match.group(2).strip()


def _parse_if_quoted_range(rest: str, ln: int, raw: str) -> OqlCmd | None:
    """Toleruj historyczne zakresy z wcześniejszych konwersji XML:

    ``IF 'param' 'min u' .. 'max u'`` — cytowane granice z jednostką,
    ``IF 'ciśnienie' 'NC' '-10 mbar' .. 'NC' '0 mbar'`` — etykiety scalane
    do nazwy parametru (lewa) / ignorowane (prawa),
    ``IF 'param' '0 .. 1100 N'`` — zakres w jednym cytowanym tokenie,
    ``IF 'timer' 'timeout' .. 999999`` — granica jako nazwa zmiennej
    (rozwiązywana w runtime).
    """
    tokens = _expand_range_separator(tokenize(rest.strip()))
    if ".." not in tokens:
        return None

    sep = tokens.index("..")
    left, right = tokens[:sep], tokens[sep + 1:]
    if len(left) < 2 or not right:
        return None

    sensor = " ".join(left[:-1])
    min_val, min_unit = _parse_bound(left[-1])
    min_spec = None if min_val is not None else left[-1]
    max_val, max_unit, max_spec = _parse_range_upper_bound(right)

    args: dict = {
        "sensor": sensor,
        "min": min_val,
        "max": max_val,
        "unit": max_unit or min_unit or None,
    }
    if min_spec is not None:
        args["min_var"] = min_spec
    if max_spec is not None:
        args["max_var"] = max_spec
    return OqlCmd("CHECK", args, ln, raw)


def _expand_range_separator(tokens: list[str]) -> list[str]:
    if ".." in tokens:
        return tokens
    for idx, token in enumerate(tokens):
        if ".." not in token or token == "..":
            continue
        left, _, right = token.partition("..")
        expanded = tokens[:idx]
        if left.strip():
            expanded.append(left.strip())
        expanded.append("..")
        if right.strip():
            expanded.append(right.strip())
        expanded.extend(tokens[idx + 1:])
        return expanded
    return tokens


def _parse_range_upper_bound(tokens: list[str]) -> tuple[float | int | None, str, str | None]:
    for token in reversed(tokens):
        value, unit = _parse_bound(token)
        if value is not None:
            return value, unit, None
    return None, "", tokens[-1]


def parse_IF(rest: str, ln: int, raw: str) -> OqlCmd:
    match = IF_RE.match(rest.strip())
    if match:
        return OqlCmd(
            "CHECK",
            {
                "sensor": match.group(1),
                "min": to_num(match.group(2)),
                "max": to_num(match.group(3)),
                "unit": match.group(4),
            },
            ln,
            raw,
        )

    quoted_range = _parse_if_quoted_range(rest, ln, raw)
    if quoted_range is not None:
        return quoted_range

    cmp_match = IF_CMP_RE.match(rest.strip())
    if cmp_match:
        args: dict = {
            "param": cmp_match.group(1),
            "operator": cmp_match.group(2),
            "value": cmp_match.group(3),
        }
        if cmp_match.group(4) is not None:
            args["or_param"] = cmp_match.group(4)
            args["or_operator"] = cmp_match.group(5)
            args["or_value"] = cmp_match.group(6)
        if cmp_match.group(7):
            args["else_clause"] = cmp_match.group(7).strip()
        return OqlCmd("IF", args, ln, raw)

    raise ValueError(
        f"IF wymaga: sensor min .. max [unit] albo "
        f"'param' <op> 'value' [OR ...] (linia {ln})"
    )


def _make_minmax_parser(cmd: str):
    """Factory: require sensor + value [unit], return OqlCmd(cmd, {sensor, value, unit})."""
    def parser(tokens: list[str], ln: int, raw: str) -> OqlCmd:
        _require(tokens, 2, cmd, ln, "sensor value [unit]")
        sensor = tokens[0]
        value_tokens = tokens[1:]
        if len(value_tokens) == 1 and re.search(r"\s", value_tokens[0]):
            # quoted combined form: MIN 'sensor' '48 mbar'
            value_tokens = value_tokens[0].split()
        value, unit = _split_value_unit(value_tokens)
        return OqlCmd(cmd, {"sensor": sensor, "value": value, "unit": unit}, ln, raw)
    return parser


parse_MIN = _make_minmax_parser("MIN")
parse_MAX = _make_minmax_parser("MAX")


def parse_SAMPLE(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 2, "SAMPLE", ln, "sensor START|STOP [interval]")
    sensor = tokens[0]
    direction = tokens[1].upper()
    if direction not in {"START", "STOP"}:
        raise ValueError(
            f"SAMPLE: drugi argument musi być START lub STOP (linia {ln})"
        )
    interval_ms: Optional[int] = None
    if len(tokens) > 2:
        interval_ms = duration_to_ms(tokens[2])
    return OqlCmd(
        "SAMPLE",
        {"sensor": sensor, "direction": direction, "interval_ms": interval_ms},
        ln,
        raw,
    )


def _make_message_parser(cmd: str):
    """Factory: join all tokens as a message, return OqlCmd(cmd, {message})."""
    def parser(tokens: list[str], ln: int, raw: str) -> OqlCmd:
        message = " ".join(tokens)
        return OqlCmd(cmd, {"message": message}, ln, raw)
    return parser


parse_LOG = _make_message_parser("LOG")
parse_ERROR = _make_message_parser("ERROR")
parse_CORRECT = _make_message_parser("CORRECT")


def parse_PROMPT(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``PROMPT 'msg'`` — kanoniczna instrukcja operatora w OQL v5."""
    _require(tokens, 1, "PROMPT", ln, "'instrukcja dla operatora'")
    return OqlCmd("PROMPT", {"message": " ".join(tokens)}, ln, raw)


def _make_call_parser(cmd: str, field: str, required_desc: str):
    """Factory: require one token + rest as args, return OqlCmd(cmd, {field, args})."""
    def parser(tokens: list[str], ln: int, raw: str) -> OqlCmd:
        _require(tokens, 1, cmd, ln, required_desc)
        return OqlCmd(cmd, {field: tokens[0], "args": tokens[1:]}, ln, raw)
    return parser


parse_CALL = _make_call_parser("CALL", "macro", "macro-name [args...]")

parse_INCLUDE = _make_single_field_parser("INCLUDE", "path", '"path.oql"')


parse_FUNC_CALL = _make_call_parser("FUNC", "name", '"func-name" [args...]')


def parse_VAL(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 1, "VAL", ln, "param [unit]")
    unit = tokens[1] if len(tokens) > 1 else None
    return OqlCmd("VAL", {"param": tokens[0], "unit": unit}, ln, raw)


def parse_ELSE(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 2, "ELSE", ln, "ERROR|INFO 'message'")
    action = tokens[0].upper()
    if action not in {"ERROR", "INFO"}:
        raise ValueError(
            f"ELSE: pierwszy argument musi być ERROR lub INFO (linia {ln})"
        )
    return OqlCmd(
        "ELSE", {"action": action, "message": " ".join(tokens[1:])}, ln, raw
    )


parse_GOTO = _make_single_field_parser("GOTO", "target", "target")


def _range_bound(tokens: list[str]) -> tuple[float | int, Optional[str], str]:
    """Parse a RANGE bound: ``['4.2', 'mbar']`` or quoted ``['4.2 mbar']``.

    Returns ``(value, unit, spec)`` where ``spec`` is the bound exactly as
    written (np. ``'11.0 bar'``) — lowering zachowuje oryginalny zapis liczby.
    """
    if len(tokens) == 1 and re.search(r"\s", tokens[0]):
        tokens = tokens[0].split()
    value, unit = _split_value_unit(tokens)
    return value, unit, " ".join(tokens)


def parse_RANGE(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``RANGE 'param' 'min [unit]' .. 'max [unit]'`` — deklaratywny zakres (v5)."""
    _require(tokens, 4, "RANGE", ln, "'param' 'min [unit]' .. 'max [unit]'")
    sensor = tokens[0]
    try:
        sep = tokens.index("..")
    except ValueError:
        raise ValueError(
            f"RANGE wymaga separatora '..' między granicami "
            f"(np. RANGE 'param' '4.2 mbar' .. '6.0 mbar', linia {ln})"
        ) from None
    lo_tokens = tokens[1:sep]
    hi_tokens = tokens[sep + 1 :]
    if not lo_tokens or not hi_tokens:
        raise ValueError(
            f"RANGE wymaga granicy po obu stronach separatora '..' (linia {ln})"
        )
    try:
        min_value, min_unit, min_spec = _range_bound(lo_tokens)
        max_value, max_unit, max_spec = _range_bound(hi_tokens)
    except ValueError as exc:
        raise ValueError(f"RANGE: nieprawidłowa granica ({exc}, linia {ln})") from exc
    if min_unit and max_unit and min_unit != max_unit:
        raise ValueError(
            f"RANGE: jednostki granic muszą być identyczne "
            f"({min_unit!r} vs {max_unit!r}, linia {ln})"
        )
    unit = min_unit or max_unit
    return OqlCmd(
        "RANGE",
        {
            "sensor": sensor,
            "min": min_value,
            "max": max_value,
            "unit": unit,
            "min_spec": min_spec,
            "max_spec": max_spec,
        },
        ln,
        raw,
    )


_WAIT_UNTIL_DEFAULT_EVERY_MS = 1000
_WAIT_UNTIL_SHAPE = "'param' 'min [unit]' .. 'max [unit]' [EVERY 'czas'] TIMEOUT 'czas'"


def _wait_until_duration(keyword: str, tokens: list[str], ln: int) -> int:
    if len(tokens) != 1:
        raise ValueError(
            f"WAIT_UNTIL … {keyword} wymaga dokładnie jednego czasu, np. {keyword} '1 s' (linia {ln})"
        )
    try:
        ms = duration_to_ms(tokens[0])
    except (ValueError, KeyError) as exc:
        raise ValueError(f"WAIT_UNTIL … {keyword}: {exc} (linia {ln})") from exc
    if ms <= 0:
        raise ValueError(
            f"WAIT_UNTIL … {keyword} wymaga dodatniego czasu, nie {tokens[0]!r} (linia {ln})"
        )
    return ms


def parse_WAIT_UNTIL(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``WAIT_UNTIL 'param' 'min' .. 'max' [EVERY 'czas'] TIMEOUT 'czas'``.

    Warunek wstępny, nie werdykt: runtime odpytuje ``param`` co ``EVERY``
    (domyślnie 1 s, nie dłużej niż TIMEOUT), aż wartość będzie w zakresie
    (włącznie). Po ``TIMEOUT`` przebieg kończy się błędem jak ``ERROR``.
    Dozwolony w ``TASK:``; nie spełnia wymagań kryterium ``TEST_STEP:``.
    Parytet z ``@semcod/oqlts`` ``parseWAIT_UNTIL``.
    """
    _require(tokens, 6, "WAIT_UNTIL", ln, _WAIT_UNTIL_SHAPE)
    upper = [str(token).upper() for token in tokens]

    def keyword_at(name: str) -> int:
        return next((idx for idx, token in enumerate(upper) if idx > 0 and token == name), -1)

    every_idx, timeout_idx = keyword_at("EVERY"), keyword_at("TIMEOUT")
    if timeout_idx < 0:
        raise ValueError(f"WAIT_UNTIL wymaga TIMEOUT 'czas' ({_WAIT_UNTIL_SHAPE}, linia {ln})")
    tail_start = min(every_idx, timeout_idx) if every_idx >= 0 else timeout_idx
    try:
        range_cmd = parse_RANGE(tokens[:tail_start], ln, raw)
    except ValueError as exc:
        raise ValueError(re.sub(r"^RANGE", "WAIT_UNTIL", str(exc))) from exc
    timeout_end = every_idx if every_idx > timeout_idx else None
    timeout_ms = _wait_until_duration("TIMEOUT", tokens[timeout_idx + 1:timeout_end], ln)
    if every_idx >= 0:
        every_end = timeout_idx if timeout_idx > every_idx else None
        every_ms = _wait_until_duration("EVERY", tokens[every_idx + 1:every_end], ln)
    else:
        every_ms = min(_WAIT_UNTIL_DEFAULT_EVERY_MS, timeout_ms)
    if every_ms > timeout_ms:
        raise ValueError(f"WAIT_UNTIL: EVERY nie może być dłuższy niż TIMEOUT (linia {ln})")
    args = dict(range_cmd.args)
    args.update({"every_ms": every_ms, "timeout_ms": timeout_ms})
    return OqlCmd("WAIT_UNTIL", args, ln, raw)


_IF_DELTA_IN_DEFAULT_EVERY_MS = 500
_IF_DELTA_IN_SHAPE = "'param' '<|>|<=|>=' 'próg [unit]' 'czas' [EVERY 'interwał']"
_IF_DELTA_IN_OPS = {"<", "<=", ">", ">="}
_DELTA_IN_CMDS = {"IF_DELTA_IN", "IF_PREDELTA_IN"}


def _delta_in_duration(name: str, keyword: str, tokens: list[str], ln: int) -> int:
    if len(tokens) != 1:
        raise ValueError(
            f"{name} … {keyword} wymaga dokładnie jednego czasu, np. {keyword} '500 ms' (linia {ln})"
        )
    try:
        ms = duration_to_ms(tokens[0])
    except (ValueError, KeyError) as exc:
        raise ValueError(f"{name} … {keyword}: {exc} (linia {ln})") from exc
    if ms <= 0:
        raise ValueError(
            f"{name} … {keyword} wymaga dodatniego czasu, nie {tokens[0]!r} (linia {ln})"
        )
    return ms


def _if_delta_in_duration(keyword: str, tokens: list[str], ln: int) -> int:
    return _delta_in_duration("IF_DELTA_IN", keyword, tokens, ln)


def _parse_delta_in(name: str, tokens: list[str], ln: int, raw: str) -> OqlCmd:
    _require(tokens, 4, name, ln, _IF_DELTA_IN_SHAPE)
    upper = [str(token).upper() for token in tokens]
    every_idx = next((idx for idx, token in enumerate(upper) if idx > 0 and token == "EVERY"), -1)
    core = tokens[:every_idx] if every_idx >= 0 else tokens
    if len(core) != 4:
        raise ValueError(f"{name} wymaga: {_IF_DELTA_IN_SHAPE} (linia {ln})")

    sensor = str(core[0]).strip()
    if not sensor:
        raise ValueError(f"{name} wymaga niepustej nazwy sensora (linia {ln})")

    op = str(core[1]).strip().replace("≤", "<=").replace("≥", ">=")
    if op not in _IF_DELTA_IN_OPS:
        raise ValueError(
            f"{name} wymaga operatora <, <=, > lub >=, nie {core[1]!r} (linia {ln})"
        )

    match = DELTA_RE.match(str(core[2]).strip())
    if not match:
        raise ValueError(
            f"{name} wymaga dodatniego progu zmiany, np. '1.0 mbar', nie {core[2]!r} (linia {ln})"
        )
    threshold = to_num(match.group(1))
    if float(threshold) <= 0:
        raise ValueError(
            f"{name} wymaga dodatniego progu zmiany, nie {core[2]!r} (linia {ln})"
        )
    unit = match.group(2).strip() or None

    try:
        window_ms = duration_to_ms(core[3])
    except (ValueError, KeyError) as exc:
        raise ValueError(f"{name}: {exc} (linia {ln})") from exc
    if window_ms <= 0:
        raise ValueError(
            f"{name} wymaga dodatniego czasu obserwacji, nie {core[3]!r} (linia {ln})"
        )

    if every_idx >= 0:
        every_ms = _delta_in_duration(name, "EVERY", tokens[every_idx + 1 :], ln)
    else:
        every_ms = min(_IF_DELTA_IN_DEFAULT_EVERY_MS, window_ms)
    if every_ms > window_ms:
        raise ValueError(
            f"{name}: EVERY nie może być dłuższy niż czas obserwacji (linia {ln})"
        )

    return OqlCmd(
        name,
        {
            "sensor": sensor,
            "operator": op,
            "threshold": threshold,
            "unit": unit,
            "window_ms": window_ms,
            "window_s": window_ms / 1000.0,
            "every_ms": every_ms,
        },
        ln,
        raw,
    )


def parse_IF_DELTA_IN(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``IF_DELTA_IN '<param>' '<|>|<=|>=' '<próg [unit]>' '<czas>' [EVERY '<interwał>']``.

    Kryterium ``TEST_STEP:``: bada bezwzględną zmianę ``|p(t) - p0|`` w zadanym oknie
    czasu i zapisuje wynik logiczny (``True``/``False``) dla ``VAL '<param>' 'bool'``.
    Parytet z ``@semcod/oqlts`` ``parseIF_DELTA_IN``.
    """
    return _parse_delta_in("IF_DELTA_IN", tokens, ln, raw)


def parse_IF_PREDELTA_IN(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``IF_PREDELTA_IN '<param>' '<|>|<=|>=' '<próg [unit]>' '<czas>' [EVERY '<interwał>']``.

    Składnia i wynik jak ``IF_DELTA_IN``. Dodatkowo dopasowuje liniową charakterystykę
    do dotychczasowych odczytów i prognozuje ``|Δ|`` na koniec okna; gdy prognoza nie
    spełnia warunku, kończy się ``False`` natychmiast, bez czekania na faktyczne
    przekroczenie progu ani na upływ czasu.
    """
    return _parse_delta_in("IF_PREDELTA_IN", tokens, ln, raw)


_PRESSURE_UNITS: dict[str, tuple[str, float]] = {
    "pa": ("Pa", 0.01),
    "hpa": ("hPa", 1.0),
    "mbar": ("mbar", 1.0),
    "kpa": ("kPa", 10.0),
    "bar": ("bar", 1000.0),
}
_PRESSURE_DEFAULT_EVERY_MS = 200
_PRESSURE_DEFAULT_TIMEOUT_MS = 20_000
_CALIBRATE_PRESSURE_DEFAULT_TIMEOUT_MS = 30_000
_PRESSURE_DEFAULT_TOLERANCE_MBAR = 0.3
_PRESSURE_DEFAULT_LIMIT_MIN_MBAR = -25.0
_PRESSURE_DEFAULT_LIMIT_MAX_MBAR = 25.0
_PRESSURE_NUM_UNIT_RE = re.compile(r"^\s*([+-]?\d+(?:[.,]\d+)?)\s*([A-Za-z%°/]*)\s*$")
_CALIBRATE_PRESSURE_SHAPE = "'sensor' [TIMEOUT '<czas>'] [EVERY '<czas>'] [LIMIT '<min [unit]>' .. '<max [unit]>']"
_PRESSURE_SHAPE = "'sensor' '<cel [unit]>' [TOLERANCE '<tol [unit]>'] [TIMEOUT '<czas>'] [EVERY '<czas>'] [LIMIT '<min [unit]>' .. '<max [unit]>']"


def _clean_pressure_num(value: float) -> float | int:
    rounded = round(float(value), 9)
    return int(rounded) if rounded == int(rounded) else rounded


def _canon_pressure_unit(raw_unit: str | None, cmd_name: str, ln: int) -> str | None:
    if raw_unit is None:
        return None
    text = str(raw_unit).strip()
    if not text:
        return None
    entry = _PRESSURE_UNITS.get(text.lower())
    if entry is None:
        raise ValueError(
            f"{cmd_name}: nieobsługiwana jednostka ciśnienia {text!r} "
            f"(dozwolone: mbar, hPa, Pa, kPa, bar, linia {ln})"
        )
    return entry[0]


def _convert_pressure_value(value: float, from_unit: str, to_unit: str) -> float | int:
    src = _PRESSURE_UNITS[from_unit.lower()][1]
    dst = _PRESSURE_UNITS[to_unit.lower()][1]
    return _clean_pressure_num(float(value) * src / dst)


def _split_pressure_quantity(raw_token: str, cmd_name: str, ln: int) -> tuple[float | int, str | None]:
    match = _PRESSURE_NUM_UNIT_RE.match(str(raw_token or ""))
    if not match:
        raise ValueError(f"{cmd_name}: oczekiwano wartości ciśnienia z jednostką, nie {raw_token!r} (linia {ln})")
    num = to_num(match.group(1))
    unit = _canon_pressure_unit(match.group(2) or None, cmd_name, ln)
    return num, unit


def _consume_pressure_value(tokens: list[str], idx: int, cmd_name: str, ln: int) -> tuple[float | int, str | None, int]:
    if idx >= len(tokens):
        raise ValueError(f"{cmd_name}: brak wartości liczbowej (linia {ln})")
    value, unit = _split_pressure_quantity(tokens[idx], cmd_name, ln)
    if unit is None and idx + 1 < len(tokens) and tokens[idx + 1].strip().lower() in _PRESSURE_UNITS:
        unit = _PRESSURE_UNITS[tokens[idx + 1].strip().lower()][0]
        return value, unit, idx + 2
    return value, unit, idx + 1


def _parse_pressure_duration(tokens: list[str], idx: int, cmd_name: str, kw: str, ln: int) -> tuple[int, int]:
    if idx >= len(tokens):
        raise ValueError(f"{cmd_name} … {kw} wymaga czasu, np. {kw} '200 ms' (linia {ln})")
    try:
        ms = duration_to_ms(tokens[idx])
    except (ValueError, KeyError) as exc:
        raise ValueError(f"{cmd_name} … {kw}: {exc} (linia {ln})") from exc
    if ms <= 0:
        raise ValueError(f"{cmd_name} … {kw} wymaga dodatniego czasu, nie {tokens[idx]!r} (linia {ln})")
    return ms, idx + 1


def _parse_pressure_limit(
    tokens: list[str], idx: int, cmd_name: str, ln: int,
) -> tuple[tuple[float | int, str | None, float | int, str | None], int]:
    lo_val, lo_unit, after_lo = _consume_pressure_value(tokens, idx, f"{cmd_name} LIMIT", ln)
    if after_lo >= len(tokens) or tokens[after_lo] != "..":
        raise ValueError(f"{cmd_name} … LIMIT wymaga '..' między granicami (linia {ln})")
    hi_val, hi_unit, after_hi = _consume_pressure_value(tokens, after_lo + 1, f"{cmd_name} LIMIT", ln)
    return (lo_val, lo_unit, hi_val, hi_unit), after_hi


def _parse_pressure_clauses(
    tokens: list[str], start: int, cmd_name: str, ln: int, allowed: set[str],
) -> tuple[dict[str, object], int | None, int | None, tuple[float | int, str | None, float | int, str | None] | None]:
    seen: set[str] = set()
    tolerance_spec: dict[str, object] | None = None
    timeout_ms: int | None = None
    every_ms: int | None = None
    limit_spec = None
    idx = start
    while idx < len(tokens):
        kw = str(tokens[idx]).upper()
        if kw not in allowed:
            raise ValueError(f"{cmd_name}: nieoczekiwany argument {tokens[idx]!r} (linia {ln})")
        if kw in seen:
            raise ValueError(f"{cmd_name}: zduplikowana klauzula {kw} (linia {ln})")
        seen.add(kw)
        idx += 1
        if kw == "TOLERANCE":
            val, unit, idx = _consume_pressure_value(tokens, idx, f"{cmd_name} TOLERANCE", ln)
            if float(val) <= 0:
                raise ValueError(f"{cmd_name}: TOLERANCE musi być dodatnia (linia {ln})")
            tolerance_spec = {"value": val, "unit": unit}
        elif kw == "TIMEOUT":
            timeout_ms, idx = _parse_pressure_duration(tokens, idx, cmd_name, "TIMEOUT", ln)
        elif kw == "EVERY":
            every_ms, idx = _parse_pressure_duration(tokens, idx, cmd_name, "EVERY", ln)
        elif kw == "LIMIT":
            limit_spec, idx = _parse_pressure_limit(tokens, idx, cmd_name, ln)
    return tolerance_spec or {}, timeout_ms, every_ms, limit_spec


def parse_CALIBRATE_PRESSURE(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``CALIBRATE_PRESSURE '<sensor>' [TIMEOUT '<czas>'] [EVERY '<czas>'] [LIMIT '<min>' .. '<max>']``.

    Kalibracja charakterystyki pneumatycznej toru LP z założoną maską.
    Parytet z ``@semcod/oqlts`` ``parseCALIBRATE_PRESSURE``.
    """
    _require(tokens, 1, "CALIBRATE_PRESSURE", ln, _CALIBRATE_PRESSURE_SHAPE)
    sensor = str(tokens[0]).strip()
    if not sensor:
        raise ValueError(f"CALIBRATE_PRESSURE wymaga niepustej nazwy sensora (linia {ln})")
    _, timeout_ms, every_ms, limit_spec = _parse_pressure_clauses(
        tokens, 1, "CALIBRATE_PRESSURE", ln, {"TIMEOUT", "EVERY", "LIMIT"},
    )
    resolved_timeout = timeout_ms if timeout_ms is not None else _CALIBRATE_PRESSURE_DEFAULT_TIMEOUT_MS
    resolved_every = every_ms if every_ms is not None else min(_PRESSURE_DEFAULT_EVERY_MS, resolved_timeout)
    if resolved_every > resolved_timeout:
        raise ValueError(f"CALIBRATE_PRESSURE: EVERY nie może być dłuższy niż TIMEOUT (linia {ln})")

    if limit_spec is not None:
        lo_val, lo_unit, hi_val, hi_unit = limit_spec
        unit = lo_unit or hi_unit or "mbar"
        limit_min = _convert_pressure_value(float(lo_val), lo_unit or unit, unit)
        limit_max = _convert_pressure_value(float(hi_val), hi_unit or unit, unit)
    else:
        unit = "mbar"
        limit_min = _clean_pressure_num(_PRESSURE_DEFAULT_LIMIT_MIN_MBAR)
        limit_max = _clean_pressure_num(_PRESSURE_DEFAULT_LIMIT_MAX_MBAR)
    if float(limit_min) >= float(limit_max):
        raise ValueError(f"CALIBRATE_PRESSURE: LIMIT min musi być mniejszy niż max (linia {ln})")

    return OqlCmd(
        "CALIBRATE_PRESSURE",
        {
            "sensor": sensor,
            "unit": unit,
            "limit_min": limit_min,
            "limit_max": limit_max,
            "every_ms": resolved_every,
            "timeout_ms": resolved_timeout,
        },
        ln,
        raw,
    )


def parse_PRESSURE(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``PRESSURE '<sensor>' '<cel [unit]>' [TOLERANCE '...'] [TIMEOUT '...'] [EVERY '...'] [LIMIT '<min>' .. '<max>']``.

    Regulacja ciśnienia do wartości zadanej (nadciśnienie, podciśnienie, upust).
    Parytet z ``@semcod/oqlts`` ``parsePRESSURE``.
    """
    _require(tokens, 2, "PRESSURE", ln, _PRESSURE_SHAPE)
    sensor = str(tokens[0]).strip()
    if not sensor:
        raise ValueError(f"PRESSURE wymaga niepustej nazwy sensora (linia {ln})")

    clauses = {"TOLERANCE", "TIMEOUT", "EVERY", "LIMIT"}
    first_kw = next((i for i in range(1, len(tokens)) if str(tokens[i]).upper() in clauses), len(tokens))
    target_val, target_unit, consumed_end = _consume_pressure_value(tokens[:first_kw], 1, "PRESSURE", ln)
    if consumed_end != first_kw:
        raise ValueError(f"PRESSURE: nieoczekiwany argument {tokens[consumed_end]!r} przed klauzulą (linia {ln})")

    tol_spec, timeout_ms, every_ms, limit_spec = _parse_pressure_clauses(
        tokens, first_kw, "PRESSURE", ln, clauses,
    )
    unit = target_unit or (limit_spec[1] or limit_spec[3] if limit_spec else None) or (tol_spec.get("unit") if tol_spec else None) or "mbar"  # type: ignore[assignment]
    unit = str(unit)
    target = _convert_pressure_value(float(target_val), target_unit or unit, unit)

    if tol_spec:
        tol_unit = str(tol_spec.get("unit") or unit)
        tolerance = _convert_pressure_value(float(tol_spec["value"]), tol_unit, unit)
    else:
        tolerance = _convert_pressure_value(_PRESSURE_DEFAULT_TOLERANCE_MBAR, "mbar", unit)

    resolved_timeout = timeout_ms if timeout_ms is not None else _PRESSURE_DEFAULT_TIMEOUT_MS
    resolved_every = every_ms if every_ms is not None else min(_PRESSURE_DEFAULT_EVERY_MS, resolved_timeout)
    if resolved_every > resolved_timeout:
        raise ValueError(f"PRESSURE: EVERY nie może być dłuższy niż TIMEOUT (linia {ln})")

    if limit_spec is not None:
        lo_val, lo_unit, hi_val, hi_unit = limit_spec
        limit_min = _convert_pressure_value(float(lo_val), lo_unit or unit, unit)
        limit_max = _convert_pressure_value(float(hi_val), hi_unit or unit, unit)
    else:
        limit_min = _convert_pressure_value(_PRESSURE_DEFAULT_LIMIT_MIN_MBAR, "mbar", unit)
        limit_max = _convert_pressure_value(_PRESSURE_DEFAULT_LIMIT_MAX_MBAR, "mbar", unit)
    if float(limit_min) >= float(limit_max):
        raise ValueError(f"PRESSURE: LIMIT min musi być mniejszy niż max (linia {ln})")
    if float(target) < float(limit_min) or float(target) > float(limit_max):
        raise ValueError(
            f"PRESSURE: wartość zadana {target} {unit} wykracza poza LIMIT {limit_min}..{limit_max} {unit} (linia {ln})"
        )

    return OqlCmd(
        "PRESSURE",
        {
            "sensor": sensor,
            "target": target,
            "tolerance": tolerance,
            "unit": unit,
            "limit_min": limit_min,
            "limit_max": limit_max,
            "every_ms": resolved_every,
            "timeout_ms": resolved_timeout,
        },
        ln,
        raw,
    )


_TASK_FIELDS = {"TITLE", "VAL", "PASS", "FAIL"}


def parse_TASK(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``TASK`` — instrukcja/dialog operatora (dialekt c2004).

    Formy zgodności generowane przez starsze wersje buildera c2004:

    * ``TASK 'param' 'opis'`` — tytuł/opis zadania powiązany z parametrem,
    * ``TASK TITLE|VAL|PASS|FAIL 'msg'`` — pole dialogu zadania.

    W OQL v5 samodzielna instrukcja operatora ma kanoniczną postać
    ``PROMPT 'msg'``. ``TASK TITLE`` jest przyjmowane tylko po to, aby parser
    mógł zwrócić precyzyjną podpowiedź migracji.
    """
    _require(tokens, 2, "TASK", ln, "'param' 'opis' | TITLE|VAL|PASS|FAIL 'msg'")
    head = tokens[0].upper()
    if head in _TASK_FIELDS and len(tokens) == 2:
        return OqlCmd(
            "TASK",
            {"field": head.lower(), "message": tokens[1]},
            ln,
            raw,
        )
    return OqlCmd(
        "TASK",
        {"param": tokens[0], "message": " ".join(tokens[1:])},
        ln,
        raw,
    )


def parse_PASS(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``PASS 'message'`` — werdykt pozytywny (v5, alias semantyczny CORRECT).

    Toleruje też dialekt c2004 ``PASS 'param' 'message'`` (dwa cytowane
    tokeny): pierwszy to nazwa parametru, drugi to komunikat werdyktu.
    """
    _require(tokens, 1, "PASS", ln, "'message' | 'param' 'message'")
    if len(tokens) == 2:
        return OqlCmd("PASS", {"param": tokens[0], "message": tokens[1]}, ln, raw)
    return OqlCmd("PASS", {"message": " ".join(tokens)}, ln, raw)


def parse_FAIL(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """``FAIL 'message' [GOTO 'target' | RETRY n]`` — werdykt negatywny (v5).

    Toleruje też dialekt c2004 ``FAIL 'param' 'message'`` (dwa cytowane
    tokeny bez GOTO/RETRY): pierwszy to nazwa parametru, drugi komunikat.
    """
    _require(tokens, 1, "FAIL", ln, "'message' [GOTO 'target' | RETRY n]")
    tail_idx = None
    for idx, token in enumerate(tokens[1:], start=1):
        if token.upper() in {"GOTO", "RETRY"}:
            tail_idx = idx
            break
    if tail_idx is None:
        if len(tokens) == 2:
            return OqlCmd(
                "FAIL", {"param": tokens[0], "message": tokens[1]}, ln, raw
            )
        return OqlCmd("FAIL", {"message": " ".join(tokens)}, ln, raw)

    args: dict = {"message": " ".join(tokens[:tail_idx])}
    keyword = tokens[tail_idx].upper()
    tail = tokens[tail_idx + 1 :]
    if keyword == "GOTO":
        if len(tail) != 1:
            raise ValueError(
                f"FAIL … GOTO wymaga dokładnie jednego celu 'target' (linia {ln})"
            )
        args["goto"] = tail[0]
    else:  # RETRY
        if len(tail) != 1:
            raise ValueError(
                f"FAIL … RETRY wymaga liczby powtórzeń (linia {ln})"
            )
        try:
            count = int(tail[0])
        except ValueError:
            raise ValueError(
                f"FAIL … RETRY wymaga liczby całkowitej, nie {tail[0]!r} (linia {ln})"
            ) from None
        if count < 1:
            raise ValueError(
                f"FAIL … RETRY wymaga liczby dodatniej (linia {ln})"
            )
        args["retry"] = count
    return OqlCmd("FAIL", args, ln, raw)


def parse_REPEAT(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    if not tokens or tokens[0].upper() == "STOP":
        return OqlCmd("REPEAT", {"action": "stop"}, ln, raw)
    return OqlCmd("REPEAT", {"action": "start", "count": tokens[0]}, ln, raw)


def parse_NOOP(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """Terminatory bloków legacy (``ENDIF``/``FI``) — w płaskim modelu OQL
    ``IF`` jest warunkiem inline, więc terminator nie niesie akcji (no-op)."""
    return OqlCmd("NOOP", {}, ln, raw)


# ── Dispatch table ───────────────────────────────────────────────

def parse_TESTQL(tokens: list[str], ln: int, raw: str) -> OqlCmd:
    """Generyczny parser komend TestQL (API/ASSERT/EXPECT/GUI/recorder).

    Zachowuje surowe tokeny i nazwę komendy — semantykę nadaje adapter
    (``_lower_testql``), kierując rodzinę komendy do handlera runtime.
    """
    stripped = raw.strip()
    command = stripped.split(None, 1)[0].upper() if stripped else ""
    return OqlCmd(
        "TESTQL",
        {"command": command, "tokens": tokens, "raw": raw},
        ln,
        raw,
    )


#: Komendy TestQL (API/GUI/hardware-assert) używane przez scenariusze c2004.
#: Runtime ma handlery api/assert/expect; GUI/recorder lecą jako no-op action.
_TESTQL_COMMANDS: tuple[str, ...] = (
    "API", "API_GET", "API_POST", "API_PUT", "API_DELETE",
    "ASSERT_STATUS", "ASSERT_JSON", "ASSERT_SENSOR", "ASSERT_VALVE",
    "ASSERT_CONTAINS", "ASSERT_VISIBLE", "ASSERT_TEXT",
    "EXPECT_DEVICE",
    "NAVIGATE", "CLICK", "INPUT", "SELECT_DEVICE", "SELECT_INTERVAL",
    "START_TEST", "STEP_COMPLETE", "RECORD_START", "RECORD_STOP",
    # Declarative browser HUI runtime. OqlOS preserves these as TESTQL no-op
    # commands; @semcod/oqlts compiles and executes them in connect-test.
    "HUI_POLL", "HUI_BUTTON", "HUI_HOLD",
    "ALIAS", "RUN", "EMIT", "APPEND_EVENT",
    # Stable process URIs (c2004://<domain>/<resource>/<kind>/<verb>). Same
    # class as RUN/HUI_POLL above — the browser runtime resolves and executes
    # them — but they were left out when the process layer landed, so a
    # scenario using RUN_URI parsed in oqlts and failed here with
    # "nieznana komenda".
    "RUN_URI", "HUI_POLL_URI",
    # Named process catalog consumed by connect-oql-system/connect-test. These
    # declarations carry routing metadata and must remain side-effect free in
    # the Python interpreter, just like HUI_POLL_URI.
    "PROCESS", "PROCESS_OUTPUT", "HUI_POLL_PROCESS",
    # Declarative report projection. The browser runtime validates the safe
    # table/key allow-list and persists the immutable protocol JSON artifact;
    # OqlOS preserves the commands so the same file has parser parity.
    "REPORT_TEMPLATE", "REPORT_SOURCE",
)


DISPATCHERS = {
    "SET":     parse_SET,
    "GET":     parse_GET,
    "READ":    parse_GET,    # alias for readability
    "WAIT":    parse_WAIT,
    "TIMER":   parse_WAIT,   # 2026-07 dialect spelling of WAIT/SET WAIT
    "SAVE":    parse_SAVE,
    "TASK":    parse_TASK,   # dialekt c2004: instrukcja/dialog operatora
    "PROMPT":  parse_PROMPT, # v5: samodzielna instrukcja operatora
    "MIN":     parse_MIN,
    "MAX":     parse_MAX,
    "SAMPLE":  parse_SAMPLE,
    "LOG":     parse_LOG,
    "ERROR":   parse_ERROR,
    "CORRECT": parse_CORRECT,
    "CALL":    parse_CALL,
    "INCLUDE": parse_INCLUDE,
    "FUNC":    parse_FUNC_CALL,
    "REPEAT":  parse_REPEAT,
    "IF_DELTA": parse_IF_DELTA,
    "IF_DELTA_IN": parse_IF_DELTA_IN,
    "IF_PREDELTA_IN": parse_IF_PREDELTA_IN,
    "CALIBRATE_PRESSURE": parse_CALIBRATE_PRESSURE,
    "PRESSURE": parse_PRESSURE,
    "VAL":     parse_VAL,
    "ELSE":    parse_ELSE,
    "GOTO":    parse_GOTO,
    "RANGE":   parse_RANGE,   # v5: deklaratywny zakres (CHECK = alias historyczny)
    "PASS":    parse_PASS,    # v5: alias semantyczny CORRECT
    "FAIL":    parse_FAIL,    # v5: alias semantyczny ERROR (+ GOTO / RETRY)
    "WAIT_UNTIL": parse_WAIT_UNTIL,  # v6: warunek wstępny (nie werdykt), dozwolony w TASK
    "ENDIF":   parse_NOOP,    # terminator legacy bloku IF (no-op w modelu inline)
    "FI":      parse_NOOP,    # alias ENDIF
    **{cmd: parse_TESTQL for cmd in _TESTQL_COMMANDS},
}

#: Ordered list of canonical base commands (used by documentation tests).
BASE_COMMANDS: tuple[str, ...] = (
    "SET", "GET", "WAIT", "SAVE", "CHECK",
    "MIN", "MAX", "SAMPLE",
    "LOG", "ERROR", "CALL", "INCLUDE", "IF_DELTA",
)


# ── Main parser ──────────────────────────────────────────────────

REPEAT_BLOCK_RE = re.compile(r"^(\s*)REPEAT\s+(\d+)\s*:\s*$", re.IGNORECASE)


def _line_indent(line: str) -> int:
    expanded = str(line or "").replace("\t", "    ")
    return len(expanded) - len(expanded.lstrip(" "))


def _expand_repeat_block_lines(lines: list[str]) -> list[str]:
    expanded: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = REPEAT_BLOCK_RE.match(line)
        if not match:
            expanded.append(line)
            i += 1
            continue

        repeat_indent = _line_indent(match.group(1))
        count = max(0, int(match.group(2)))
        block: list[str] = []
        j = i + 1
        while j < len(lines):
            candidate = lines[j]
            if candidate.strip() and _line_indent(candidate) <= repeat_indent:
                break
            block.append(candidate)
            j += 1

        if not block:
            expanded.append(line)
            i += 1
            continue

        block_expanded = _expand_repeat_block_lines(block)
        for _ in range(count):
            expanded.extend(block_expanded)
        i = j
    return expanded


def _expand_repeat_blocks(text: str) -> list[str]:
    return _expand_repeat_block_lines((text or "").splitlines())


def _handle_top_level_line(
    doc: "OqlDoc", raw: str, line: str, ln: int
) -> bool:
    """Handle a top-level line (INCLUDE directive or metadata). Returns True if consumed."""
    if line.upper().startswith("INCLUDE "):
        try:
            tokens = tokenize(line.split(None, 1)[1])
            doc.includes.append(parse_INCLUDE(tokens, ln, line))
        except ValueError as exc:
            doc.errors.append(str(exc))
        return True

    if line.upper().startswith("IMPORT "):
        path = line.split(None, 1)[1].strip().strip("'\"")
        doc.includes.append(OqlCmd("IMPORT", {"path": path}, ln, line))
        return True

    meta = META_RE.match(line)
    if meta and not BLOCK_RE.match(line) and not FUNC_INLINE_NAME_RE.match(line):
        key_raw = meta.group(1)
        key = key_raw.upper()
        doc.meta[key_raw.lower()] = meta.group(2).strip().strip("'\"")
        if doc.oql_version >= OQL_VERSION_V5 and key_raw != key:
            doc.errors.append(
                f"Linia {ln}: metadane {key_raw!r} w VERSION: {doc.oql_version} "
                f"wymagają wielkich liter; użyj '{key}:'"
            )
        if key not in _KNOWN_META_KEYS:
            doc.warnings.append(
                f"Linia {ln}: nieznane metadane {key_raw!r} — zachowane"
            )
        return True
    return False


def _handle_block_header(
    doc: "OqlDoc", line: str, ln: int, version_info: object
) -> "OqlBlock | None":
    """Parse a block header line. Returns the new block if matched, else None."""
    block = BLOCK_RE.match(line)
    if not block:
        return _inline_func_block(doc, line, ln)
    source_type, name = _block_header_values(block)
    if source_type == "EVENT":
        name = name.strip("'\"")
    _validate_block_header(doc, source_type, name, ln, version_info)
    block_type = "GOAL" if source_type in {"TASK", "TEST", "TEST_STEP"} else source_type
    new_block = OqlBlock(
        type=block_type, name=name, line=ln, source_type=source_type
    )
    doc.blocks.append(new_block)
    return new_block


def _inline_func_block(doc: OqlDoc, line: str, ln: int) -> OqlBlock | None:
    func_inline = FUNC_INLINE_NAME_RE.match(line)
    if not func_inline:
        return None
    name = func_inline.group(1).strip(chr(39) + chr(34))
    new_block = OqlBlock(type="FUNC", name=name, line=ln, source_type="FUNC")
    doc.blocks.append(new_block)
    return new_block


def _block_header_values(block) -> tuple[str, str]:
    name = block.group(2).strip() if block.group(2) else ""
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1].strip()
    return block.group(1).upper(), name


def _validate_block_header(
    doc: OqlDoc, source_type: str, name: str, ln: int, version_info: object,
) -> None:
    if source_type == "EVENT":
        name = name.strip(chr(39) + chr(34))
        if not name:
            doc.errors.append(
                f"Linia {ln}: EVENT wymaga nazwy, np. EVENT 'frontend.ready':"
            )
    if version_info.effective >= OQL_VERSION_V5 and source_type in {"GOAL", "TEST"}:
        replacement = "TASK: albo TEST_STEP:" if version_info.effective >= OQL_VERSION_CURRENT else "TASK:"
        suffix = " i nazwę przez NAME '...'" if name else ""
        doc.errors.append(
            f"Linia {ln}: {source_type} w VERSION: {version_info.effective} jest składnią legacy; "
            f"użyj {replacement}{suffix}"
        )
    elif (
        version_info.effective >= OQL_VERSION_V4
        and source_type in {"GOAL", "TASK", "TEST", "TEST_STEP"}
        and name
    ):
        doc.errors.append(
            f"Linia {ln}: w VERSION: {version_info.effective} "
            f"użyj '{source_type}:' i nazwy przez 'NAME ...'"
        )

def _handle_macro_body_line(line: str, ln: int, current: "OqlBlock") -> None:
    """Append a deferred line to a MACRO/FUNC block body."""
    parts_peek = line.split(None, 2)
    if (
        len(parts_peek) >= 3
        and parts_peek[0].upper() == "SET"
        and parts_peek[1].upper() == "NAME"
    ):
        current.name = parts_peek[2].strip("'\"")
    elif len(parts_peek) >= 2 and parts_peek[0].upper() == "NAME":
        # 2026-07 dialect: bare NAME instead of SET NAME.
        current.name = " ".join(parts_peek[1:]).strip("'\"")
    current.raw_cmds.append((ln, line))


def _handle_set_name(line: str, current: "OqlBlock") -> bool:
    """Handle SET NAME / bare NAME — updates block name. Returns True if consumed."""
    parts = line.split(None, 1)
    head = parts[0].upper()
    if head == "NAME":
        # 2026-07 dialect: ``NAME 'X'`` without the SET prefix.
        tokens = tokenize(parts[1] if len(parts) > 1 else "")
        if not tokens:
            return False
        current.name = " ".join(tokens).strip("'\"")
        return True
    if head != "SET":
        return False
    tokens = tokenize(parts[1] if len(parts) > 1 else "")
    if len(tokens) >= 2 and tokens[0].upper() == "NAME":
        current.name = " ".join(tokens[1:]).strip("'\"")
        return True
    return False


def _validate_canonical_name_syntax(doc: "OqlDoc", line: str, ln: int) -> None:
    """Require bare NAME in v5 while retaining the v3/v4 parser alias."""
    match = re.match(r"^SET\s+NAME(?:\s+(.*))?$", line, re.IGNORECASE)
    if doc.oql_version < OQL_VERSION_V5 or not match:
        return
    value = (match.group(1) or "'<nazwa>'").strip()
    doc.errors.append(
        f"Linia {ln}: SET NAME w VERSION: {doc.oql_version} jest składnią legacy; "
        f"użyj NAME {value}"
    )


def _handle_modifier_cmd(
    doc: "OqlDoc", line: str, ln: int, cmd: str, rest: str, current: "OqlBlock"
) -> bool:
    """Handle CORRECT/ERROR that modify the previous condition. Returns True if consumed."""
    if cmd not in ("CORRECT", "ERROR"):
        return False
    if not current.cmds:
        return False
    last_cmd = current.cmds[-1]
    if last_cmd.cmd in {"CHECK", "IF_DELTA", "IF_DELTA_IN", "IF_PREDELTA_IN"}:
        tokens = tokenize(rest)
        message = " ".join(tokens)
        key = "correct_msg" if cmd == "CORRECT" else "error_msg"
        last_cmd.args[key] = message
        return True
    doc.errors.append(
        f"Linia {ln}: {cmd} musi występować bezpośrednio po CHECK lub IF_DELTA"
    )
    return True


def _parse_and_append_command(
    doc: "OqlDoc", line: str, ln: int, cmd: str, rest: str, current: "OqlBlock"
) -> None:
    """Parse a regular command and append it to the current block."""
    try:
        tokens = tokenize(rest)
        _validate_legacy_command(doc, cmd, tokens, ln)
        parsed = _parse_command(cmd, rest, tokens, ln, line, doc)
    except ValueError as exc:
        doc.errors.append(str(exc))
        return
    if parsed is None:
        return
    current.cmds.append(parsed)


def _validate_legacy_command(doc: OqlDoc, cmd: str, tokens: list[str], ln: int) -> None:
    is_legacy_delay = cmd == "WAIT" or (
        cmd == "SET" and bool(tokens) and tokens[0].strip().upper() in _SET_DELAY_ALIASES
    )
    if doc.oql_version >= OQL_VERSION_V5 and is_legacy_delay:
        duration = " ".join(tokens[1:] if cmd == "SET" else tokens)
        suggestion = f"TIMER '{duration}'" if duration else "TIMER '<czas>'"
        spelling = f"SET {tokens[0].strip().upper()}" if cmd == "SET" else cmd
        doc.errors.append(
            f"Linia {ln}: {spelling} w VERSION: {doc.oql_version} jest składnią legacy; "
            f"użyj {suggestion}"
        )
    if doc.oql_version >= OQL_VERSION_V5 and cmd == "TASK" and tokens and tokens[0].strip().upper() == "TITLE":
        message_text = " ".join(tokens[1:])
        message = "'" + message_text.replace("'", "\\'") + "'" if message_text else "'<instrukcja>'"
        doc.errors.append(
            f"Linia {ln}: TASK TITLE w VERSION: {doc.oql_version} jest składnią legacy; "
            f"użyj PROMPT {message}"
        )


def _parse_command(
    cmd: str, rest: str, tokens: list[str], ln: int, line: str, doc: OqlDoc
) -> OqlCmd | None:
    if cmd == "CHECK":
        return parse_CHECK(rest, ln, line)
    if cmd == "IF":
        return parse_IF(rest, ln, line)
    handler = DISPATCHERS.get(cmd)
    if handler is None:
        doc.errors.append(f"Linia {ln}: nieznana komenda {cmd!r}")
        return None
    return handler(tokens, ln, line)


def _validate_oql_version(doc: "OqlDoc", version_info: object) -> None:
    """Emit doc errors for unsupported or missing OQL version declarations."""
    if not version_info.declared:
        doc.meta["version"] = str(version_info.effective)
        return
    if version_info.declared not in SUPPORTED_OQL_VERSIONS:
        doc.errors.append(
            f"Nieobsługiwana wersja OQL: {version_info.declared} "
            f"(obsługiwane: {', '.join(str(v) for v in SUPPORTED_OQL_VERSIONS)})"
        )
    if (
        version_info.effective >= OQL_VERSION_V4
        and version_info.first_meaningful_line
        and not re.match(
            rf"^VERSION\s*:\s*{version_info.effective}\s*$",
            version_info.first_meaningful_line,
            re.IGNORECASE,
        )
    ):
        line_no = version_info.first_meaningful_line_number or 1
        doc.errors.append(
            f"Linia {line_no}: pierwsza istotna linia musi mieć postać "
            f"'VERSION: {version_info.effective}'"
        )


def _check_unnamed_goals(doc: "OqlDoc", version_info: object) -> None:
    """Report runnable blocks missing their required NAME declaration."""
    if version_info.effective < OQL_VERSION_V4:
        return
    for block in doc.blocks:
        if block.type == "GOAL" and not block.name:
            if version_info.effective >= OQL_VERSION_V5:
                source_type = block.source_type or "TASK"
                doc.errors.append(
                    f"Linia {block.line}: {source_type} w VERSION: {version_info.effective} "
                    "wymaga 'NAME ...' jako pierwszej komendy"
                )
            else:
                doc.errors.append(
                    f"Linia {block.line}: GOAL w VERSION: {version_info.effective} "
                    f"wymaga 'NAME ...' / 'SET NAME ...' jako pierwszej komendy"
                )


def _produced_param(cmd: OqlCmd) -> str | None:
    """Return the value name made available by a command, if any."""
    if cmd.cmd == "FUNC":
        assignment = _func_assignment(cmd)
        return assignment[0] if assignment else None
    fields = {"SET": "target", "GET": "sensor", "VAL": "param"}
    field = fields.get(cmd.cmd)
    if cmd.cmd == "SAMPLE" and cmd.args.get("direction") == "START":
        field = "sensor"
    if field is None:
        return None
    return str(cmd.args.get(field) or "").strip() or None


def _func_assignment(cmd: OqlCmd) -> tuple[str, list[str]] | None:
    if cmd.cmd != "FUNC":
        return None
    tokens = [str(cmd.args.get("name") or ""), *map(str, cmd.args.get("args") or [])]
    if len(tokens) < 3 or tokens[1] != "=":
        return None
    inputs = tokens[3].split(",") if len(tokens) > 3 else []
    return tokens[0].strip(), [item.strip() for item in inputs if item.strip()]


def _constraint_numbers(cmd: OqlCmd) -> list[float]:
    keys: tuple[str, ...] = ()
    if cmd.cmd in {"CHECK", "RANGE"}:
        keys = ("min", "max")
    elif cmd.cmd in {"MIN", "MAX"}:
        keys = ("value",)
    elif cmd.cmd in _DELTA_IN_CMDS:
        keys = ("threshold",)
    elif cmd.cmd == "IF":
        keys = ("value", "or_value")
    values: list[float] = []
    for key in keys:
        raw = cmd.args.get(key)
        if raw is None:
            continue
        try:
            values.append(float(str(raw).split()[0].replace(",", ".")))
        except (TypeError, ValueError):
            continue
    return values


def _validate_semantics(doc: OqlDoc) -> None:
    """Validate v6 runnable roles and add non-fatal flow warnings."""
    if doc.oql_version >= OQL_VERSION_CURRENT:
        _validate_v6_roles(doc)
    _validate_flow(doc)


def _validate_v6_roles(doc: OqlDoc) -> None:
    expectation_cmds = {
        "MIN", "MAX", "RANGE", "CHECK", "IF", "IF_DELTA", "IF_DELTA_IN", "IF_PREDELTA_IN",
        "PASS", "FAIL",
    }
    criterion_cmds = {
        "MIN", "MAX", "RANGE", "CHECK", "IF", "IF_DELTA", "IF_DELTA_IN", "IF_PREDELTA_IN"
    }
    observation_cmds = {"VAL", "GET"}
    for block in doc.goals():
        _validate_v6_block(
            doc, block, expectation_cmds, criterion_cmds, observation_cmds
        )


def _validate_v6_block(
    doc: OqlDoc, block: OqlBlock, expectation_cmds: set[str],
    criterion_cmds: set[str], observation_cmds: set[str],
) -> None:
    source_type = block.source_type or "TASK"
    command_names = {cmd.cmd for cmd in block.cmds}
    if source_type == "TASK" and command_names & expectation_cmds:
        first = next(cmd for cmd in block.cmds if cmd.cmd in expectation_cmds)
        doc.errors.append(
            f"Linia {first.line}: TASK w VERSION: {doc.oql_version} zawiera oczekiwanie "
            f"{first.cmd}; użyj TEST_STEP: dla mierzonej, raportowanej walidacji"
        )
        return
    if source_type != "TEST_STEP":
        return

    is_manual = "PROMPT" in command_names
    _validate_test_step_requirements(
        doc, block, command_names, is_manual, criterion_cmds, observation_cmds
    )
    _validate_test_step_units(doc, block)


def _validate_test_step_requirements(
    doc: OqlDoc, block: OqlBlock, command_names: set[str], is_manual: bool,
    criterion_cmds: set[str], observation_cmds: set[str],
) -> None:
    if not (command_names & criterion_cmds) and not is_manual:
        doc.errors.append(
            f"Linia {block.line}: TEST_STEP wymaga kryterium MIN/MAX/RANGE/CHECK/IF "
            "albo PROMPT dla oceny operatora"
        )
    if not (command_names & observation_cmds) and not is_manual:
        doc.errors.append(f"Linia {block.line}: TEST_STEP wymaga odczytu VAL lub GET")
    if "PASS" not in command_names or "FAIL" not in command_names:
        doc.errors.append(
            f"Linia {block.line}: TEST_STEP wymaga pary werdyktów PASS i FAIL"
        )


def _validate_test_step_units(doc: OqlDoc, block: OqlBlock) -> None:
    for cmd in block.cmds:
        unit = str(cmd.args.get("unit") or "").strip()
        if cmd.cmd == "VAL" and unit.startswith("*"):
            doc.errors.append(
                f"Linia {cmd.line}: VAL w VERSION: {doc.oql_version} wymaga rzeczywistej "
                "jednostki (np. 'mbar'), nie '*'"
            )


def _validate_flow(doc: OqlDoc) -> None:
    commands = [cmd for block in doc.goals() for cmd in block.cmds]
    declared = {value for cmd in commands if (value := _produced_param(cmd))}
    produced: set[str] = set()
    samples: dict[str, int] = {}

    for cmd in commands:
        _validate_flow_command(doc, cmd, declared, produced, samples)

        if output := _produced_param(cmd):
            produced.add(output)

    for sensor, line in samples.items():
        doc.warnings.append(
            f"Linia {line}: SAMPLE {sensor!r} START bez STOP przed końcem scenariusza"
        )


def _validate_flow_command(
    doc: OqlDoc, cmd: OqlCmd, declared: set[str], produced: set[str],
    samples: dict[str, int],
) -> None:
    assignment = _func_assignment(cmd)
    if assignment:
        result, inputs = assignment
        for input_name in inputs:
            if _is_uninitialized_input(input_name, result, declared, produced):
                doc.warnings.append(
                    f"Linia {cmd.line}: FUNC {result!r} używa {input_name!r} "
                    "przed inicjalizacją"
                )
    if any(abs(value) >= 999999 for value in _constraint_numbers(cmd)):
        doc.warnings.append(f"Linia {cmd.line}: {cmd.cmd} używa atrapy granicy ±999999")
    _track_sample(doc, cmd, samples)


def _is_uninitialized_input(
    input_name: str, result: str, declared: set[str], produced: set[str],
) -> bool:
    try:
        float(input_name.replace(",", "."))
    except ValueError:
        return input_name not in produced and (input_name == result or input_name not in declared)
    return False


def _track_sample(doc: OqlDoc, cmd: OqlCmd, samples: dict[str, int]) -> None:
    if cmd.cmd != "SAMPLE":
        return
    sensor = str(cmd.args.get("sensor") or "").strip()
    direction = str(cmd.args.get("direction") or "").upper()
    if direction == "START":
        if sensor in samples:
            doc.warnings.append(
                f"Linia {cmd.line}: SAMPLE {sensor!r} uruchomiono ponownie bez STOP"
            )
        else:
            samples[sensor] = cmd.line
    elif direction == "STOP" and samples.pop(sensor, None) is None:
        doc.warnings.append(
            f"Linia {cmd.line}: SAMPLE {sensor!r} STOP bez wcześniejszego START"
        )


def _parse_block_command(
    doc: OqlDoc, line: str, ln: int, current: OqlBlock,
) -> None:
    _validate_canonical_name_syntax(doc, line, ln)
    if current.type in ("MACRO", "FUNC"):
        _handle_macro_body_line(line, ln, current)
        return
    parts = line.split(None, 1)
    cmd = parts[0].upper()
    rest = parts[1] if len(parts) > 1 else ""
    if _handle_set_name(line, current):
        return
    if _handle_modifier_cmd(doc, line, ln, cmd, rest, current):
        return
    _parse_and_append_command(doc, line, ln, cmd, rest, current)


def _parse_source_line(
    doc: OqlDoc, raw: str, line: str, ln: int, current: OqlBlock | None,
    version_info: object,
) -> OqlBlock | None:
    if not line or line.startswith("#") or GRANT_RE.match(line):
        return current
    if current is None and _handle_top_level_line(doc, raw, line, ln):
        return None
    new_block = _handle_block_header(doc, line, ln, version_info)
    if new_block is not None:
        return new_block
    if current is None:
        doc.errors.append(f"Linia {ln}: komenda poza blokiem: {line!r}")
        return None
    if not (raw.startswith(" ") or raw.startswith("\t")):
        doc.errors.append(f"Linia {ln}: komenda musi być wcięta: {line!r}")
        return current
    _parse_block_command(doc, line, ln, current)
    return current


def _parse_document_body(doc: OqlDoc, text: str, version_info: object) -> None:
    current: OqlBlock | None = None
    for ln, raw in enumerate(_expand_repeat_blocks(text), 1):
        current = _parse_source_line(doc, raw, raw.strip(), ln, current, version_info)


def parse_oql(text: str, filename: str = "<string>") -> OqlDoc:
    """Parse OQL source into an :class:`OqlDoc`.

    The parser never raises — all problems are collected in
    :pyattr:`OqlDoc.errors` / :pyattr:`OqlDoc.warnings` so higher layers
    can report them uniformly.
    """

    version_info = resolve_oql_version(text)
    doc = OqlDoc(
        filename=filename,
        oql_version=version_info.effective,
        declared_version=version_info.declared,
    )

    _validate_oql_version(doc, version_info)

    _parse_document_body(doc, text, version_info)

    _check_unnamed_goals(doc, version_info)
    _validate_semantics(doc)

    return doc


# ── Smoke-print helpers (CLI debug) ──────────────────────────────


def format_doc(doc: OqlDoc) -> str:
    """Pretty-print for ad-hoc debugging."""

    lines: list[str] = []
    if doc.meta:
        lines.append("META:")
        for key, value in doc.meta.items():
            lines.append(f"  {key} = {value}")
        lines.append("")
    for block in doc.blocks:
        lines.append(f"{block.type} {block.name}:")
        for cmd in block.cmds:
            lines.append(f"  {cmd}")
        lines.append("")
    if doc.errors:
        lines.append("ERRORS:")
        for err in doc.errors:
            lines.append(f"  ✗ {err}")
    if doc.warnings:
        lines.append("WARNINGS:")
        for warn in doc.warnings:
            lines.append(f"  ! {warn}")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover — manual smoke test
    import sys

    SAMPLE = """
VERSION: 4
SCENARIO: Przykładowy test maski
DEVICE: BA / PSS 7000 / Dräger

CONFIG reset:
  SET pompa-1 0
  SET zawór-sc 0
  SET WAIT '500 ms'

GOAL:
  SET NAME [test-ciśnienia]
  SET pompa-1 5.0 l/min
  SET WAIT '3 s'
  GET AI02
  CHECK 6.0 <= AI02 <= 8.0 bar
  SAVE ciśnienie-sc

GOAL:
  SET NAME [test z spacjami]
  SET [pompa głównego obiegu] 5.0 l/min
  SET WAIT '1 s'
"""
    target = sys.argv[1] if len(sys.argv) > 1 else None
    source = open(target, encoding="utf-8").read() if target else SAMPLE
    print(format_doc(parse_oql(source, target or "<sample>")))
