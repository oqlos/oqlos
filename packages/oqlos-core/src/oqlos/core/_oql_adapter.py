"""Adapter: convert :class:`OqlDoc` produced by ``oql_parser`` into the
existing :class:`CqlDocument` AST consumed by the runtime interpreter.

This keeps the flat OQL grammar (v3/v4) fully executable by reusing the
mature action/condition handlers in ``_interpreter_actions.py`` without
touching them.

The adapter also performs two lightweight transformations:

* ``INCLUDE "file.oql"`` — inlines macro libraries from adjacent files
  (search order: absolute path, path relative to the including file,
  path relative to ``oqlos/oql-scenario``).
* ``CALL name [args]`` — expands registered ``MACRO`` bodies; extra
  positional tokens after the name are substituted as ``$1``, ``$2``…
  inside the macro body (string replacement on the raw argument text).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from oqlos.models.dsl_models import (
    CqlAction,
    CqlCondition,
    CqlDocument,
    CqlGoal,
    CqlMetadata,
    CqlStep,
)

from .oql_parser import (
    DISPATCHERS,
    OqlBlock,
    OqlCmd,
    OqlDoc,
    parse_CHECK,
    parse_oql,
    tokenize,
)


# ── Helpers ──────────────────────────────────────────────────────


def _fmt_value(value, unit) -> str:
    if unit:
        return f"{value} {unit}"
    return str(value)


def _scenarios_root() -> Path:
    """Default search root for ``INCLUDE`` directives."""
    override = os.environ.get("OQLOS_SCENARIOS_DIR")
    if override:
        return Path(override)
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (parent / "oql-scenario", parent.parent / "oql-scenario"):
            if candidate.is_dir():
                return candidate
    return Path.home() / "oqlos" / "oql-scenario"


def _resolve_include(path: str, base: Path | None) -> Path | None:
    """Try to find an included file relative to common locations."""
    candidate = Path(path)
    if candidate.is_absolute() and candidate.is_file():
        return candidate
    roots: list[Path] = []
    if base is not None:
        roots.append(base.parent)
    roots.append(_scenarios_root())
    for root in roots:
        hit = (root / path).resolve()
        if hit.is_file():
            return hit
    return None


def _substitute_args(raw: str, args: list[str]) -> str:
    """Substitute ``$1``, ``$2``… placeholders in ``raw``."""
    if not args:
        return raw
    result = raw
    for idx, value in enumerate(args, start=1):
        result = re.sub(rf"\${idx}\b", value, result)
    return result


# ── Macro registry + INCLUDE resolution ──────────────────────────


class _MacroRegistry:
    """Collect ``MACRO`` definitions (raw body lines) from the root
    document plus includes.  Bodies are parsed lazily after ``$N``
    substitution at expansion time.
    """

    def __init__(self) -> None:
        self._macros: dict[str, list[tuple[int, str]]] = {}

    def register(self, block: OqlBlock) -> None:
        self._macros[block.name] = list(block.raw_cmds)

    def get(self, name: str) -> list[tuple[int, str]] | None:
        return self._macros.get(name)


def _load_includes(
    doc: OqlDoc,
    macros: _MacroRegistry,
    base: Path | None,
    seen: set[Path],
) -> None:
    """Recursively inline INCLUDE directives and register their macros."""

    # IMPORT composes authorization/scenario layers in the store/editor. It is
    # preserved by the parser as a dependency edge, but only INCLUDE inlines
    # executable macro files in the Python runtime.
    pending: list[OqlCmd] = [cmd for cmd in doc.includes if cmd.cmd == "INCLUDE"]
    for block in doc.blocks:
        for cmd in block.cmds:
            if cmd.cmd == "INCLUDE":
                pending.append(cmd)

    for cmd in pending:
        path = cmd.args.get("path", "")
        resolved = _resolve_include(path, base)
        if resolved is None:
            doc.errors.append(
                f"INCLUDE {path!r}: nie znaleziono pliku (linia {cmd.line})"
            )
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            sub_source = resolved.read_text(encoding="utf-8")
        except OSError as exc:
            doc.errors.append(f"INCLUDE {path!r}: {exc}")
            continue
        sub_doc = parse_oql(sub_source, str(resolved))
        _load_includes(sub_doc, macros, resolved, seen)
        for block in sub_doc.blocks:
            if block.type == "MACRO":
                macros.register(block)
        doc.errors.extend(sub_doc.errors)
        doc.warnings.extend(sub_doc.warnings)

    # Register macros defined in the current document (after includes so
    # local definitions can override library ones).
    for block in doc.blocks:
        if block.type == "MACRO":
            macros.register(block)


# ── OQL command → CqlAction ──────────────────────────────────────


# ── Individual OQL command lowerers ─────────────────────────────────


def _lower_include(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return []


_LUNG_STATS = frozenset({"MIN", "MAX", "AVG", "DELTA"})


def _valid_lung_directive(args: list[str]) -> bool:
    """Validate declarative Connect Scenario ``CALL 'LUNG'`` table directives."""
    if not args or any(not isinstance(a, str) or not a.strip() for a in args):
        return False
    action = args[0]
    if action == "END":
        return len(args) == 1
    if action == "TABLE":
        if len(args) == 6:
            return args[2] == "LABEL" and args[4] == "EVERY"
        if len(args) == 8:
            return args[2] == "LABEL" and args[4] == "EVERY" and args[6] == "MOTION"
        return False
    if action == "COLUMN":
        return (
            len(args) == 8
            and args[2] == "LABEL"
            and args[4] in _LUNG_STATS
            and args[6] == "UNIT"
        )
    if action == "ROW":
        if len(args) == 4:
            return args[2] == "LABEL"
        if len(args) == 6:
            return args[2] == "LABEL" and args[4] == "FOR"
        return False
    return False


def _lower_call(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    macro_name = cmd.args["macro"]
    args = list(cmd.args.get("args") or [])
    body = macros.get(macro_name)
    if body is None:
        if macro_name == "LUNG":
            if _valid_lung_directive(args):
                # Declarative recording directive: log without inventing hardware actuation.
                return [CqlAction(kind="log", args=f"LUNG {' '.join(args)}", raw=cmd.raw)]
            return [
                CqlAction(
                    kind="error",
                    args=f"Nieprawidłowa dyrektywa LUNG: {' '.join(args)}",
                    raw=cmd.raw,
                )
            ]
        return [CqlAction(kind="error", args=f"Nieznane makro: {macro_name}", raw=cmd.raw)]
    if macro_name in visiting:
        return [CqlAction(kind="error", args=f"Rekurencyjne makro: {macro_name}", raw=cmd.raw)]
    expanded: list[CqlAction] = []
    for ln, raw_line in body:
        inner = _parse_macro_line(raw_line, ln, args)
        if inner is None:
            expanded.append(
                CqlAction(
                    kind="error",
                    args=f"Makro {macro_name!r}: błąd linii {ln}: {raw_line!r}",
                    raw=raw_line,
                )
            )
            continue
        expanded.extend(_cmd_to_actions(inner, macros, visiting + (macro_name,)))
    return expanded


def _lower_set(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    target = cmd.args["target"]
    raw_value = _fmt_value(cmd.args["value"], cmd.args.get("unit"))
    if str(target or "").strip().lower() in {"wait", "delay", "pause", "timeout"}:
        return [CqlAction(kind="wait", args=raw_value, raw=cmd.raw)]
    return [CqlAction(kind="set", target=target, args=raw_value, raw=cmd.raw)]


def _lower_get(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [CqlAction(kind="val", target=cmd.args["sensor"], args="", raw=cmd.raw)]


def _lower_wait(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    token = cmd.args.get("raw") or f"{cmd.args.get('ms', 0)}ms"
    return [CqlAction(kind="wait", args=token, raw=cmd.raw)]


def _lower_save(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [CqlAction(kind="save", target=cmd.args["label"], raw=cmd.raw)]


def _make_lower_minmax(kind: str):
    """Factory: lower a MIN/MAX OqlCmd into a matching CqlAction."""
    def lower(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
        args = _fmt_value(cmd.args["value"], cmd.args.get("unit"))
        return [CqlAction(kind=kind, target=cmd.args["sensor"], args=args, raw=cmd.raw)]
    return lower


_lower_min = _make_lower_minmax("min")
_lower_max = _make_lower_minmax("max")


#: Granice-sentinele legacy konwertera: ±999999 = strona nieograniczona.
_UNBOUNDED_SENTINEL = 999999


def _lower_check(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    sensor = cmd.args["sensor"]
    min_val, max_val = cmd.args.get("min"), cmd.args.get("max")
    min_var, max_var = cmd.args.get("min_var"), cmd.args.get("max_var")
    fail_message = _check_fail_message(cmd, sensor, min_val, max_val, min_var, max_var)
    pass_message = cmd.args.get("correct_msg") or ""
    if _has_bounded_range(min_val, max_val, min_var, max_var):
        return [_bounded_check_action(cmd, sensor, min_val, max_val, fail_message, pass_message)]
    return _open_check_actions(
        cmd, sensor, min_val, max_val, min_var, max_var, fail_message, pass_message
    )


def _check_fail_message(cmd, sensor, min_val, max_val, min_var, max_var) -> str:
    default = (
        f"{sensor} poza zakresem "
        f"[{min_var if min_val is None else min_val}, "
        f"{max_var if max_val is None else max_val}] "
        f"{cmd.args.get('unit') or ''}"
    ).strip()
    return cmd.args.get("error_msg") or default


def _has_bounded_range(min_val, max_val, min_var, max_var) -> bool:
    return (
        min_val is not None and max_val is not None
        and not (min_var or max_var)
        and abs(min_val) < _UNBOUNDED_SENTINEL
        and abs(max_val) < _UNBOUNDED_SENTINEL
    )


def _bounded_check_action(cmd, sensor, min_val, max_val, fail_message, pass_message):
    condition = CqlCondition(
        sensor=sensor, operator="∈", value_min=min_val, value_max=max_val,
        unit=cmd.args.get("unit") or "", on_fail="ERROR",
        fail_message=fail_message, pass_message=pass_message,
    )
    return CqlAction(kind="condition", condition=condition, raw=cmd.raw)


def _open_check_actions(
    cmd, sensor, min_val, max_val, min_var, max_var, fail_message, pass_message
):
    actions: list[CqlAction] = []
    lower_spec = min_var if min_val is None else str(min_val)
    upper_spec = max_var if max_val is None else str(max_val)
    if lower_spec is not None and not (min_val is not None and min_val <= -_UNBOUNDED_SENTINEL):
        actions.append(_comparison_action(cmd, sensor, "≥", lower_spec, fail_message, pass_message))
    if upper_spec is not None and not (max_val is not None and max_val >= _UNBOUNDED_SENTINEL):
        actions.append(_comparison_action(cmd, sensor, "≤", upper_spec, fail_message, pass_message))
    return actions or [CqlAction(kind="log", args=cmd.raw, raw=cmd.raw)]


def _comparison_action(cmd, sensor, operator, spec, fail_message, pass_message):
    condition = CqlCondition(
        sensor=sensor, operator=operator, on_fail="ERROR",
        fail_message=fail_message, pass_message=pass_message,
    )
    return CqlAction(kind="condition", condition=condition, args=spec, raw=cmd.raw)


def _lower_if_delta(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    sensor = str(cmd.args.get("sensor") or "").strip()
    delta_sensor = f"Δ{sensor}" if sensor else ""
    operator = str(cmd.args.get("operator") or ">")
    threshold = float(cmd.args.get("threshold") or 0.0)
    unit = str(cmd.args.get("unit") or "").strip()
    window_s = cmd.args.get("window_s")
    window_label = f" w oknie {window_s}s" if window_s else ""
    default_fail = (
        f"delta {sensor}{window_label} {operator} {threshold} {unit}".strip()
    )
    cond = CqlCondition(
        sensor=delta_sensor,
        operator=operator,
        value=threshold,
        unit=unit,
        on_fail="ERROR",
        fail_message=cmd.args.get("error_msg") or default_fail,
        pass_message=cmd.args.get("correct_msg") or "",
    )
    return [
        CqlAction(
            kind="condition",
            condition=cond,
            args=f"window_s={window_s}" if window_s else "",
            raw=cmd.raw,
        )
    ]


def _lower_sample(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    direction = cmd.args["direction"]
    interval = cmd.args.get("interval_ms")
    args = direction if interval is None else f"{direction} {interval}ms"
    return [
        CqlAction(
            kind="sample",
            target=cmd.args["sensor"],
            method=direction,
            args=args,
            raw=cmd.raw,
        )
    ]


def _lower_log(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [CqlAction(kind="log", args=cmd.args.get("message", ""), raw=cmd.raw)]


def _lower_error_cmd(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [CqlAction(kind="error", args=cmd.args.get("message", ""), raw=cmd.raw)]


def _lower_val_cmd(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [
        CqlAction(
            kind="val",
            target=cmd.args["param"],
            args=cmd.args.get("unit") or "",
            raw=cmd.raw,
        )
    ]


_ELSE_CLAUSE_RE = re.compile(r"^(ERROR|INFO|WARNING)\s+'(.*)'\s*$", re.IGNORECASE)


def _split_else_clause(clause: str | None) -> tuple[str, str]:
    """Rozbij ogon ``ELSE ERROR|INFO 'msg'`` na (severity, message)."""
    text = str(clause or "").strip()
    if not text:
        return "", ""
    match = _ELSE_CLAUSE_RE.match(text)
    if match:
        return match.group(1).upper(), match.group(2)
    return "ERROR", text.strip("'")


def _lower_if_cmd(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """IF porównawcze → natychmiastowa ewaluacja warunku (kind=condition).

    Bez ELSE traktujemy niespełniony warunek jak ERROR — cichy skip dawałby
    fałszywy PASS w execute. RHS zostaje tekstem w ``args`` (interpreter
    rozwiązuje liczbę+jednostkę lub zmienną w runtime).
    """
    param = cmd.args.get("param", "")
    operator = cmd.args.get("operator", "")
    value = str(cmd.args.get("value", ""))
    on_fail, fail_message = _split_else_clause(cmd.args.get("else_clause"))
    on_fail = on_fail or "ERROR"

    if cmd.args.get("or_param") is not None:
        expression = (
            f"'{param}' {operator} '{value}' OR "
            f"'{cmd.args['or_param']}' {cmd.args['or_operator']} '{cmd.args['or_value']}'"
        )
        cond = CqlCondition(on_fail=on_fail, fail_message=fail_message or expression)
        return [CqlAction(kind="condition", condition=cond, args=expression, raw=cmd.raw)]

    cond = CqlCondition(
        sensor=param,
        operator=operator,
        on_fail=on_fail,
        fail_message=fail_message or f"{param} {operator} {value}",
    )
    return [CqlAction(kind="condition", condition=cond, args=value, raw=cmd.raw)]


def _lower_else_cmd(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [
        CqlAction(
            kind="else",
            method=cmd.args.get("action", ""),
            args=cmd.args.get("message", ""),
            raw=cmd.raw,
        )
    ]


def _lower_task(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """TASK (dialekt c2004) → instrukcja operatora (kind=task).

    Forma ``TASK 'param' 'opis'`` nadaje krokowi target=param. Pola
    ``TASK TITLE|VAL|PASS|FAIL`` są składnią zgodności; kanoniczna instrukcja
    operatora w OQL v5 używa ``PROMPT 'msg'``.
    """
    message = cmd.args.get("message", "")
    param = cmd.args.get("param", "")
    return [CqlAction(kind="task", target=param, args=message, raw=cmd.raw)]


def _lower_prompt(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """PROMPT → instrukcja operatora bez targetu sprzętowego."""
    return [CqlAction(kind="task", args=cmd.args.get("message", ""), raw=cmd.raw)]


#: Komendy ASSERT obsługiwane przez runtime (_ASSERT_HANDLERS). Pozostałe
#: ASSERT_* (GUI: CONTAINS/VISIBLE/TEXT) nie mają handlera — lecą jako no-op
#: action, żeby nie failować scenariusza na braku obsługi w warstwie sprzętowej.
_RUNTIME_ASSERTS = {"ASSERT_STATUS", "ASSERT_JSON", "ASSERT_SENSOR", "ASSERT_VALVE"}
_API_COMMANDS = {"API", "API_GET", "API_POST", "API_PUT", "API_DELETE"}


def _lower_testql(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """TestQL (API/ASSERT/EXPECT/GUI) → właściwy kind runtime.

    API_* → kind=api (mock odpowiedzi), obsługiwane ASSERT_* → kind=assert,
    EXPECT_* → kind=expect. Komendy GUI/recorder i nieobsługiwane ASSERT_*
    → kind=action (no-op w runtime sprzętowym).
    """
    command = str(cmd.args.get("command", "")).upper()
    tokens = cmd.args.get("tokens", []) or []

    if command in _API_COMMANDS:
        # 'API GET /path' → method=API_GET; 'API_GET /path' → endpoint=tokeny.
        if command == "API" and tokens:
            method = f"API_{tokens[0].upper()}"
            endpoint = " ".join(tokens[1:])
        else:
            method = command
            endpoint = " ".join(tokens)
        return [CqlAction(kind="api", method=method, args=endpoint, raw=cmd.raw)]

    if command in _RUNTIME_ASSERTS:
        return [CqlAction(kind="assert", method=command, args=cmd.raw, raw=cmd.raw)]

    if command.startswith("EXPECT_"):
        return [CqlAction(kind="expect", method=command, args=cmd.raw, raw=cmd.raw)]

    # GUI/recorder i nieobsługiwane ASSERT_* — no-op w runtime sprzętowym.
    return [CqlAction(kind="action", method=command, args=" ".join(tokens), raw=cmd.raw)]


def _lower_noop(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """Terminatory bloków (ENDIF/FI) — brak akcji w płaskim modelu."""
    return []


def _lower_goto(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    return [CqlAction(kind="goto", target=cmd.args["target"], raw=cmd.raw)]


def _lower_range(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """RANGE 'p' 'min u' .. 'max u' → dwie akcje min/max.

    ``raw`` obu akcji jest SYNTETYCZNE (``MIN 'p' 'min u'`` / ``MAX 'p' 'max u'``),
    bo generator goals JSON w c2004 (``goals_from_oql``) odtwarza kroki z linii
    ``raw`` — dzięki temu RANGE działa tam bez zmian po stronie konsumenta.
    """
    sensor = cmd.args["sensor"]
    unit = cmd.args.get("unit")
    # min_spec/max_spec zachowują oryginalny zapis liczby ('11.0 bar', nie '11 bar')
    min_args = cmd.args.get("min_spec") or _fmt_value(cmd.args["min"], unit)
    max_args = cmd.args.get("max_spec") or _fmt_value(cmd.args["max"], unit)
    return [
        CqlAction(kind="min", target=sensor, args=min_args, raw=f"MIN '{sensor}' '{min_args}'"),
        CqlAction(kind="max", target=sensor, args=max_args, raw=f"MAX '{sensor}' '{max_args}'"),
    ]


def _lower_wait_until(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """WAIT_UNTIL → jedna akcja ``wait_until``; args = ``min|max|every_ms|timeout_ms|unit``."""
    a = cmd.args
    args = "|".join(
        str(part) for part in (a["min"], a["max"], a["every_ms"], a["timeout_ms"], a.get("unit") or "")
    )
    return [CqlAction(kind="wait_until", target=a["sensor"], args=args, raw=cmd.raw)]


def _lower_if_delta_in(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """IF_DELTA_IN → jedna akcja ``if_delta_in``; args = ``operator|threshold|window_ms|every_ms|unit``."""
    a = cmd.args
    args = "|".join(
        str(part) for part in (a["operator"], a["threshold"], a["window_ms"], a["every_ms"], a.get("unit") or "")
    )
    return [CqlAction(kind="if_delta_in", target=a["sensor"], args=args, raw=cmd.raw)]


def _lower_if_predelta_in(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """IF_PREDELTA_IN → jedna akcja ``if_predelta_in``; args jak ``if_delta_in``."""
    a = cmd.args
    args = "|".join(
        str(part) for part in (a["operator"], a["threshold"], a["window_ms"], a["every_ms"], a.get("unit") or "")
    )
    return [CqlAction(kind="if_predelta_in", target=a["sensor"], args=args, raw=cmd.raw)]


def _lower_calibrate_pressure(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """CALIBRATE_PRESSURE → akcja ``calibrate_pressure``; args = ``unit|limit_min|limit_max|every_ms|timeout_ms``."""
    a = cmd.args
    args = "|".join(
        str(part) for part in (a.get("unit") or "mbar", a["limit_min"], a["limit_max"], a["every_ms"], a["timeout_ms"])
    )
    return [CqlAction(kind="calibrate_pressure", target=a["sensor"], args=args, raw=cmd.raw)]


def _lower_pressure(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """PRESSURE → akcja ``pressure``; args = ``target|tolerance|unit|limit_min|limit_max|every_ms|timeout_ms``."""
    a = cmd.args
    args = "|".join(
        str(part) for part in (
            a["target"], a["tolerance"], a.get("unit") or "mbar",
            a["limit_min"], a["limit_max"], a["every_ms"], a["timeout_ms"],
        )
    )
    return [CqlAction(kind="pressure", target=a["sensor"], args=args, raw=cmd.raw)]


def _lower_pass(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """PASS 'msg' — alias semantyczny CORRECT: komunikat werdyktu pozytywnego.

    Lowering jak ``ELSE INFO`` (kind=else) — werdykt jest deklaracją;
    o wyniku GOAL-a decydują ewaluacje MIN/MAX/RANGE.
    """
    return [
        CqlAction(kind="else", method="INFO", args=cmd.args.get("message", ""), raw=cmd.raw)
    ]


def _lower_fail(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    """FAIL 'msg' [GOTO 't' | RETRY n] — alias semantyczny ERROR (+ opcjonalny ogon).

    Ogon jest emitowany jako osobna akcja, a ``raw`` każdej akcji jest
    SYNTETYCZNE (``FAIL 'msg'`` / ``GOTO 't'`` / ``RETRY n``) — pełna linia w
    obu ``raw`` podwajałaby kroki w generatorze goals c2004, który odtwarza
    kroki z linii ``raw`` (ta sama zasada co przy lowering RANGE→MIN/MAX).
    """
    message = cmd.args.get("message", "")
    goto_target = cmd.args.get("goto")
    retry = cmd.args.get("retry")
    fail_raw = cmd.raw if not (goto_target or retry) else f"FAIL '{message}'"
    # kind=else (jak ELSE ERROR), nie kind=error: FAIL to deklaracja werdyktu —
    # bezwarunkowy kind=error obalałby każdy GOAL już w dry-run.
    actions = [CqlAction(kind="else", method="ERROR", args=message, raw=fail_raw)]
    if goto_target:
        actions.append(
            CqlAction(kind="goto", target=goto_target, raw=f"GOTO '{goto_target}'")
        )
    if retry:
        # Semantyka runtime (brak konsumenta w c2004) — patrz docs/oql-spec.md, v5.
        actions.append(CqlAction(kind="retry", args=str(retry), raw=f"RETRY {retry}"))
    return actions


def _lower_repeat(cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple) -> "list[CqlAction]":
    action = cmd.args.get("action")
    if action == "start":
        return [
            CqlAction(
                kind="loop_block",
                method="times",
                args=cmd.args.get("count", "1"),
                raw=cmd.raw,
            )
        ]
    if action == "stop":
        return [CqlAction(kind="endloop", raw=cmd.raw)]
    return []


_CMD_LOWERERS: dict = {
    "INCLUDE": _lower_include,
    "CALL": _lower_call,
    "SET": _lower_set,
    "GET": _lower_get,
    "WAIT": _lower_wait,
    "SAVE": _lower_save,
    "TASK": _lower_task,
    "MIN": _lower_min,
    "MAX": _lower_max,
    "CHECK": _lower_check,
    "IF_DELTA": _lower_if_delta,
    "IF_DELTA_IN": _lower_if_delta_in,
    "IF_PREDELTA_IN": _lower_if_predelta_in,
    "CALIBRATE_PRESSURE": _lower_calibrate_pressure,
    "PRESSURE": _lower_pressure,
    "SAMPLE": _lower_sample,
    "LOG": _lower_log,
    "ERROR": _lower_error_cmd,
    "REPEAT": _lower_repeat,
    "VAL": _lower_val_cmd,
    "IF": _lower_if_cmd,
    "ELSE": _lower_else_cmd,
    "GOTO": _lower_goto,
    "RANGE": _lower_range,
    "WAIT_UNTIL": _lower_wait_until,
    "PASS": _lower_pass,
    "FAIL": _lower_fail,
    "PROMPT": _lower_prompt,
    "TESTQL": _lower_testql,
    "NOOP": _lower_noop,
}


def _cmd_to_actions(
    cmd: OqlCmd, macros: "_MacroRegistry", visiting: tuple[str, ...] = ()
) -> "list[CqlAction]":
    """Lower a single OQL command to zero or more CqlActions."""
    lowerer = _CMD_LOWERERS.get(cmd.cmd)
    if lowerer is not None:
        return lowerer(cmd, macros, visiting)
    return [CqlAction(kind="action", method=cmd.cmd, raw=cmd.raw)]


def _parse_macro_line(
    raw_line: str, ln: int, args: list[str]
) -> OqlCmd | None:
    """Parse a single macro body line after substituting ``$N`` placeholders.

    Returns ``None`` when the line cannot be parsed.
    """
    substituted = _substitute_args(raw_line.strip(), args)
    if not substituted or substituted.startswith("#"):
        return None

    parts = substituted.split(None, 1)
    if not parts:
        return None
    cmd_name = parts[0].upper()
    rest = parts[1] if len(parts) > 1 else ""

    try:
        if cmd_name == "CHECK":
            return parse_CHECK(rest, ln, substituted)
        handler = DISPATCHERS.get(cmd_name)
        if handler is None:
            return None
        tokens = tokenize(rest)
        return handler(tokens, ln, substituted)
    except ValueError:
        return None


# ── Public entrypoint ────────────────────────────────────────────


def _has_anonymous_named_goal(source: str) -> bool:
    in_goal = False
    for raw in source.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.match(r"^(GOAL|TASK|TEST|TEST_STEP|CONFIG|MACRO)\b.*:\s*$", stripped, re.IGNORECASE):
            in_goal = bool(re.match(r"^(GOAL|TASK|TEST|TEST_STEP)\s*:\s*$", stripped, re.IGNORECASE))
            continue
        if not in_goal:
            continue
        if not raw.startswith((" ", "\t")):
            in_goal = False
            continue
        if re.match(r"^[ \t]+(SET\s+)?NAME\b", raw, re.IGNORECASE):
            return True
    return False


def is_flat_oql(source: str) -> bool:
    """Heuristic: detect flat OQL source (v3/v4/v5).

    Returns ``True`` when the text clearly uses OQL syntax, including:
    - explicit ``VERSION`` header,
    - canonical anonymous ``TASK:`` blocks named by an indented ``NAME`` line,
    - anonymous legacy ``GOAL:`` blocks named by an indented ``SET NAME`` line,
    - ``GOAL name:`` / ``CONFIG name:`` / ``MACRO name:`` style blocks,
    - top-level ``INCLUDE "..."`` directives.

    For ambiguous ``GOAL:`` inputs without explicit version markers, this
    detector falls back to compatibility behavior for historical source shapes.
    """

    version_re = re.compile(r"^\s*VERSION\s*:\s*\d+\s*$", re.M | re.IGNORECASE)
    connectgo_re = re.compile(r"^\s*@\w+(?:\.\w+)*\s*$", re.M)
    block_re = re.compile(r"^\s*(GOAL|TASK|TEST|TEST_STEP|CONFIG|MACRO)\s+[^\s:][^:]*:\s*$", re.M)
    legacy_re = re.compile(r"^\s*(GOAL|CONFIG)[ \t]*:[ \t]*\S", re.M)
    include_re = re.compile(r"^\s*INCLUDE\s+[\"']", re.M)

    if connectgo_re.search(source):
        return False

    if version_re.search(source):
        return True

    has_new = bool(block_re.search(source) or _has_anonymous_named_goal(source) or include_re.search(source))
    has_legacy = bool(legacy_re.search(source))
    if has_new and not has_legacy:
        return True
    # If both patterns appear, treat as legacy (safer fallback).
    return has_new and not has_legacy


def oql_doc_to_runtime_document(doc: OqlDoc) -> CqlDocument:
    """Convert a syntax-level :class:`OqlDoc` into the runtime document model."""

    base = Path(doc.filename).resolve() if doc.filename and doc.filename != "<string>" else None
    macros = _MacroRegistry()
    _load_includes(doc, macros, base, seen=set())

    metadata = CqlMetadata(
        scenario_name=doc.meta.get("scenario", ""),
        device_type=doc.meta.get("device_type", "") or _split_device_field(doc.meta.get("device", ""), 0),
        device_model=doc.meta.get("device_model", "") or _split_device_field(doc.meta.get("device", ""), 1),
        manufacturer=doc.meta.get("manufacturer", "") or _split_device_field(doc.meta.get("device", ""), 2),
    )

    cdoc = CqlDocument(filename=doc.filename, metadata=metadata)
    cdoc.errors.extend(doc.errors)
    cdoc.warnings.extend(doc.warnings)

    # CONFIG blocks run first (initialization), then GOAL blocks.
    # MACRO blocks are registered but never executed directly.
    ordered_blocks: list[OqlBlock] = [
        b for b in doc.blocks if b.type == "CONFIG"
    ] + [
        b for b in doc.blocks if b.type == "GOAL"
    ]

    def _build_actions(cmds: list[OqlCmd]) -> list[CqlAction]:
        """Expand commands, grouping loop_block..endloop into loop_actions."""
        actions: list[CqlAction] = []
        i = 0
        while i < len(cmds):
            act_list = _cmd_to_actions(cmds[i], macros)
            i += 1
            if not act_list:
                continue
            first = act_list[0]
            if first.kind == "loop_block":
                # collect inner actions until endloop
                loop_inner: list[CqlAction] = []
                while i < len(cmds):
                    inner_list = _cmd_to_actions(cmds[i], macros)
                    i += 1
                    if inner_list and inner_list[0].kind == "endloop":
                        break
                    for a in inner_list:
                        loop_inner.append(a)
                first.loop_actions = loop_inner
                actions.append(first)
            else:
                for a in act_list:
                    actions.append(a)
        return actions

    for block in ordered_blocks:
        actions = _build_actions(block.cmds)
        goal_name = block.name
        if block.type == "CONFIG":
            goal_name = f"[CONFIG] {block.name}"
        step = CqlStep(number="1", name=block.name, actions=actions)
        cdoc.goals.append(
            CqlGoal(name=goal_name, description="", steps=[step])
        )

    return cdoc


def _split_device_field(device: str, index: int) -> str:
    """Split ``BA / PSS 7000 / Dräger`` on ``/`` and pick a component."""
    if not device:
        return ""
    parts = [p.strip() for p in device.split("/")]
    return parts[index] if index < len(parts) else ""


def parse_flat_oql(source: str, filename: str = "<string>") -> CqlDocument:
    """Parse flat OQL directly into the runtime document model."""
    return oql_doc_to_runtime_document(parse_oql(source, filename))


# Historical function name retained as an import-compatible alias.
oql_doc_to_cql = oql_doc_to_runtime_document
