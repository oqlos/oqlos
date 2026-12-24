"""Tests for unified v4 and v6 scenario parser gate (OQ-00)."""

from __future__ import annotations

from oqlos.core.scenario_version_gate import (
    OQL_VERSION_CURRENT,
    OQL_VERSION_V4,
    select_scenario_parser,
)

V4_FIXTURE = """VERSION: 4
GOAL:
  SET NAME 'synthetic-v4'
"""

V6_FIXTURE = """VERSION: 6
SCENARIO: Synthetic v6
TASK:
  NAME 'synthetic-task'
TEST_STEP:
  NAME 'synthetic-step'
"""

V99_FIXTURE = """VERSION: 99
SCENARIO: Unknown
"""


def test_explicit_v4_and_v6_parser_selection() -> None:
    parsers = {OQL_VERSION_V4: "oql-parser-v4", OQL_VERSION_CURRENT: "oql-parser-v6"}
    res_v4 = select_scenario_parser(V4_FIXTURE, available_parsers=parsers)
    res_v6 = select_scenario_parser(V6_FIXTURE, available_parsers=parsers)
    assert res_v4["status"] == "parser_selected"
    assert res_v4["selected_parser"] == "oql-parser-v4"
    assert res_v4["pass_allowed"] is True
    assert res_v6["status"] == "parser_selected"
    assert res_v6["selected_parser"] == "oql-parser-v6"
    assert res_v6["pass_allowed"] is True


def test_unknown_version_and_unavailable_parser_never_allow_pass() -> None:
    unknown = select_scenario_parser(V99_FIXTURE, available_parsers={OQL_VERSION_CURRENT: "oql-parser-v6"})
    assert unknown["status"] == "unknown_version"
    assert unknown["pass_allowed"] is False
    assert unknown["selected_parser"] is None

    missing = select_scenario_parser(V4_FIXTURE, available_parsers={OQL_VERSION_CURRENT: "oql-parser-v6"})
    assert missing["status"] == "parser_unavailable"
    assert missing["pass_allowed"] is False
    assert missing["selected_parser"] is None
