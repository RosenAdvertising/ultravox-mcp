"""Pinned registry, paging limits, deletes, the receptionist disclosure and README parity.

Each test runs against the synthetic vendor in ``conftest.py``.
"""

from __future__ import annotations

import asyncio
import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from mcp import Client
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.types import (
    LATEST_PROTOCOL_VERSION,
    CallToolRequestParams,
    CallToolResult,
    TextContent,
    TextResourceContents,
)

import ultravox_mcp
import ultravox_mcp.client as client_module
import ultravox_mcp.server as server

from . import test_gold_standard_contract as contract

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")

READS = {
    "get_account",
    "list_calls",
    "get_call",
    "list_call_messages",
    "list_tools",
    "get_tool",
    "list_voices",
}
WRITES = {"create_call", "create_tool"}
DELETES = {"delete_call", "delete_tool"}
PROMPTS = {
    "provision_intake_call": ["firm_name"],
    "triage_call_transcripts": [],
    "review_tool_inventory": [],
}
RESOURCES = {
    "ultravox://capabilities": "application/json",
    "ultravox://guide/workflows": "text/markdown",
    "ultravox://reference/safety": "text/markdown",
    "ultravox://security-notes": "text/markdown",
    "ultravox://voices": "application/json",
    "ultravox://tools": "application/json",
}
HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
EXPECTED_HINTS = {
    **{name: (True, False, True, True) for name in READS},
    **{name: (False, False, False, True) for name in WRITES},
    **{name: (False, True, True, True) for name in DELETES},
}
DISCLOSURE = [
    "This is an automated assistant answering for [Firm Name].",
    "I cannot give legal advice.",
    "Speaking with me does not create an attorney-client relationship with [Firm Name].",
    "This call may be recorded. If this is an emergency, hang up and call 911.",
]
CODED = r"{code}: [^:\n]+\. [^\n]+[.!]"


def call(name: str, arguments: dict[str, Any] | None = None):
    async def go():
        async with Client(server.mcp, cache=None) as sdk:
            return await sdk.call_tool(name, arguments or {})

    return asyncio.run(go())


def text(result) -> str:
    return "\n".join(part.text for part in result.content)


def prompt_text(name: str, arguments: dict[str, str] | None = None) -> str:
    async def go():
        async with Client(server.mcp, cache=None) as sdk:
            result = await sdk.get_prompt(name, arguments or {})
        lines = []
        for message in result.messages:
            assert isinstance(message.content, TextContent)
            lines.append(message.content.text)
        return "\n".join(lines)

    return asyncio.run(go())


def resource_text(uri: str) -> str:
    async def go():
        async with Client(server.mcp, cache=None) as sdk:
            result = await sdk.read_resource(uri)
        content = result.contents[0]
        assert isinstance(content, TextResourceContents)
        return content.text

    return asyncio.run(go())


def registry():
    async def go():
        return (
            await server.mcp.list_tools(),
            await server.mcp.list_prompts(),
            await server.mcp.list_resources(),
        )

    return asyncio.run(go())


def stripped(body: str) -> list[str]:
    return [line.strip() for line in body.splitlines()]


def has_run(lines: list[str], expected: list[str]) -> bool:
    """True when ``expected`` appears in ``lines`` as consecutive lines."""
    return any(
        lines[start : start + len(expected)] == expected for start in range(len(lines))
    )


# ---------------------------------------------------------------------------
# Registry pins
# ---------------------------------------------------------------------------


def test_every_tool_sets_the_four_standard_hints_explicitly() -> None:
    tools, _, _ = registry()
    assert {tool.name for tool in tools} == READS | WRITES | DELETES
    for tool in tools:
        assert tool.annotations is not None, tool.name
        hints = tool.annotations.model_dump(by_alias=True, exclude_unset=True)
        assert set(hints) == set(HINTS), tool.name
        assert all(type(value) is bool for value in hints.values()), tool.name
        assert tuple(hints[hint] for hint in HINTS) == EXPECTED_HINTS[tool.name]


def test_no_tool_has_a_custom_confirmation_parameter() -> None:
    tools, _, _ = registry()
    for tool in tools:
        assert "confirm" not in tool.input_schema["properties"], tool.name
        assert "confirm=" not in (tool.description or ""), tool.name


def test_prompt_names_and_arguments_are_pinned() -> None:
    _, prompts, _ = registry()
    found = {
        prompt.name: [argument.name for argument in prompt.arguments or []]
        for prompt in prompts
    }
    assert found == PROMPTS
    assert not any(
        argument.required for prompt in prompts for argument in prompt.arguments or []
    )


def test_resource_uris_and_mime_types_are_pinned() -> None:
    _, _, resources = registry()
    assert {
        str(resource.uri): resource.mime_type for resource in resources
    } == RESOURCES
    for resource in resources:
        assert resource.name and resource.title and resource.description


def test_capabilities_are_generated_from_the_registry() -> None:
    data = json.loads(resource_text("ultravox://capabilities"))
    assert data["name"] == "ultravox-mcp"
    assert data["version"] == ultravox_mcp.__version__
    assert data["counts"] == {
        "R": len(READS),
        "W": len(WRITES),
        "D": len(DELETES),
        "U": 0,
        "prompts": len(PROMPTS),
        "resources": len(RESOURCES),
    }
    classes = {name: entry["class"] for name, entry in data["tools"].items()}
    assert {name for name, value in classes.items() if value == "R"} == READS
    assert {name for name, value in classes.items() if value == "W"} == WRITES
    assert {name for name, value in classes.items() if value == "D"} == DELETES
    assert data["prompts"] == PROMPTS
    assert data["resources"] == sorted(RESOURCES)
    assert data["unavailable"] == []
    assert data["tools"]["list_calls"]["pagination"] == {
        "class": "PG-B",
        "parameters": {
            "page_size": {"default": 25, "maximum": 200},
            "cursor": {"default": ""},
        },
    }
    assert data["tools"]["list_tools"]["pagination"] == {
        "class": "PG-C",
        "parameters": {"page_size": {"default": 25, "maximum": 200}},
    }
    assert data["tools"]["get_tool"]["pagination"] is None


# ---------------------------------------------------------------------------
# Paging limits
# ---------------------------------------------------------------------------


def test_page_size_defaults_maximum_and_cursor_are_as_documented() -> None:
    tools, _, _ = registry()
    schemas = {tool.name: tool.input_schema["properties"] for tool in tools}
    descriptions = {tool.name: tool.description or "" for tool in tools}
    for name in ("list_calls", "list_tools", "list_voices"):
        size = schemas[name]["page_size"]
        assert (size["default"], size["minimum"], size["maximum"]) == (25, 1, 200)
        assert "(default 25, maximum 200)" in descriptions[name]
    messages = schemas["list_call_messages"]["page_size"]
    assert (messages["default"], messages["maximum"]) == (50, 200)
    assert "(default 50, maximum 200)" in descriptions["list_call_messages"]
    assert "cursor" in schemas["list_calls"]
    for name in ("list_tools", "list_voices", "list_call_messages"):
        assert "cursor" not in schemas[name]
        assert "There is no cursor" in descriptions[name]
        assert "partial" in descriptions[name]
        assert not re.search(r"\b(?:all|every|entire)\b", descriptions[name], re.I)


def test_capped_list_marks_a_201_record_collection_as_having_more(vendor) -> None:
    vendor.paged("/tools", [{"toolId": f"tool-{n:04d}"} for n in range(201)])
    result = call("list_tools", {"page_size": 200})
    data = result.structured_content
    assert not result.is_error
    assert len(data["results"]) == 200
    assert data["meta"] == {"returned": 200, "requested_limit": 200, "has_more": True}
    assert vendor.requests == [("GET", "/tools", {"pageSize": 200}, None)]


def test_list_calls_cursor_reaches_every_page(vendor) -> None:
    vendor.paged("/calls", [{"callId": f"call-{n:04d}"} for n in range(201)])
    seen: list[dict[str, Any]] = []
    cursor = ""
    while True:
        data = call(
            "list_calls", {"page_size": 100, "cursor": cursor}
        ).structured_content
        seen.extend(data["results"])
        assert data["meta"]["returned"] == len(data["results"])
        assert data["meta"]["requested_limit"] == 100
        if not data["meta"]["has_more"]:
            assert data["meta"]["next_cursor"] is None
            break
        cursor = data["meta"]["next_cursor"]
    assert [row["callId"] for row in seen] == [f"call-{n:04d}" for n in range(201)]
    assert len(vendor.requests) == 3
    assert vendor.mutations == []


def test_meta_does_not_guess_or_overwrite() -> None:
    assert server._with_meta({"results": [1, 2]}, 25)["meta"] == {
        "returned": 2,
        "requested_limit": 25,
        "has_more": None,
    }
    vendor_meta = {"results": [], "meta": {"vendor": True}}
    assert server._with_meta(vendor_meta, 25) is vendor_meta
    assert server._with_meta(["not", "a", "mapping"], 25) == ["not", "a", "mapping"]
    assert server._next_cursor("https://api.example.test/api/calls?pageSize=5") is None


@pytest.mark.parametrize(
    ("uri", "path"),
    [("ultravox://tools", "/tools"), ("ultravox://voices", "/voices")],
)
def test_live_resources_read_one_batch_of_100_rows(vendor, uri: str, path: str) -> None:
    vendor.paged(path, [{"id": f"row-{n:04d}"} for n in range(201)])
    body = json.loads(resource_text(uri))
    assert vendor.requests == [("GET", path, {"pageSize": 100}, None)]
    assert len(body["results"]) == 100
    assert body["meta"] == {"returned": 100, "requested_limit": 100, "has_more": True}
    _, _, resources = registry()
    description = {str(r.uri): r.description for r in resources}[uri]
    assert description is not None, uri
    assert description.startswith("First page of ")
    assert "up to 100 rows" in description


def test_instructions_state_real_limits_from_constants() -> None:
    instructions = server.mcp.instructions
    assert instructions is not None
    lead = instructions.split("\n\n", 1)[0]
    assert len(lead) <= 512
    assert len(instructions.encode()) <= 4096
    assert "Delete: calls and tools" in lead
    assert f"up to {client_module.MAX_PAGE_SIZE} rows" in lead
    assert "partial" in lead
    assert (
        f"page_size defaults to {client_module.DEFAULT_PAGE_SIZE} "
        f"({client_module.MESSAGES_DEFAULT_PAGE_SIZE} for list_call_messages) "
        f"and is capped at {client_module.MAX_PAGE_SIZE}"
    ) in instructions
    assert (
        f"up to {client_module.MAX_RATE_RETRIES} times within "
        f"{client_module.RETRY_BUDGET_SECONDS} seconds"
    ) in instructions
    assert "Tools cannot be updated" in instructions
    assert "confirm=" not in instructions


# ---------------------------------------------------------------------------
# Deletes
# ---------------------------------------------------------------------------

DELETE_CASES = [
    ("delete_call", "call_id", "call-0001", "/calls/call-0001"),
    ("delete_tool", "tool_id", "tool-0001", "/tools/tool-0001"),
]


@pytest.mark.parametrize(("tool", "argument", "record", "path"), DELETE_CASES)
def test_delete_sends_exactly_one_delete_request(
    vendor, tool: str, argument: str, record: str, path: str
) -> None:
    result = call(tool, {argument: record})
    assert not result.is_error
    assert result.structured_content == {"success": True}
    assert vendor.requests == [("DELETE", path, None, None)]
    assert vendor.mutations == [("DELETE", path)]


@pytest.mark.parametrize(("tool", "argument", "record", "path"), DELETE_CASES)
def test_delete_rejects_an_unsafe_identifier_before_any_request(
    vendor, tool: str, argument: str, record: str, path: str
) -> None:
    result = call(tool, {argument: "../" + record})
    assert result.is_error
    assert re.fullmatch(CODED.format(code="VALIDATION_ERROR"), text(result))
    assert argument in text(result)
    assert vendor.requests == []


@pytest.mark.parametrize(("tool", "argument", "record", "path"), DELETE_CASES)
def test_delete_of_a_missing_record_reports_not_found(
    vendor, tool: str, argument: str, record: str, path: str
) -> None:
    vendor.failure = (404, {}, {"detail": "synthetic-private-detail"})
    result = call(tool, {argument: record})
    assert result.is_error
    assert re.fullmatch(CODED.format(code="NOT_FOUND"), text(result))
    assert "list_calls or list_tools" in text(result)
    assert "synthetic-private-detail" not in text(result)
    assert vendor.mutations == [("DELETE", path)]


@pytest.mark.parametrize(("tool", "argument", "record", "path"), DELETE_CASES)
def test_delete_timeout_says_the_outcome_is_unknown(
    vendor, tool: str, argument: str, record: str, path: str
) -> None:
    import requests

    vendor.failure = requests.Timeout("synthetic-private-detail")
    result = call(tool, {argument: record})
    assert result.is_error
    assert re.fullmatch(CODED.format(code="TIMEOUT"), text(result))
    assert "the outcome is unknown" in text(result)
    assert len(vendor.requests) == 1


def test_reads_never_send_a_mutating_request(vendor) -> None:
    samples: dict[str, dict[str, Any]] = {
        "get_account": {},
        "list_calls": {},
        "get_call": {"call_id": "call-0001"},
        "list_call_messages": {"call_id": "call-0001"},
        "list_tools": {},
        "get_tool": {"tool_id": "tool-0001"},
        "list_voices": {},
    }
    assert set(samples) == READS
    for name, arguments in samples.items():
        result = call(name, arguments)
        assert not result.is_error, name
    assert vendor.mutations == []
    assert {method for method, *_ in vendor.requests} == {"GET"}


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "VALIDATION_ERROR"),
        (422, "VALIDATION_ERROR"),
        (401, "AUTH_FAILED"),
        (403, "PERMISSION_DENIED"),
        (404, "NOT_FOUND"),
        (405, "UNSUPPORTED"),
        (501, "UNSUPPORTED"),
        (500, "UPSTREAM_ERROR"),
        (503, "UPSTREAM_ERROR"),
    ],
)
def test_vendor_status_maps_to_one_coded_message(
    vendor, status: int, code: str
) -> None:
    vendor.failure = (status, {}, {"detail": "synthetic-private-detail"})
    result = call("get_account")
    assert result.is_error
    assert re.fullmatch(CODED.format(code=code), text(result)), text(result)
    assert "synthetic-private-detail" not in text(result)


def test_an_unregistered_tool_name_is_unsupported() -> None:
    context = ServerRequestContext(
        session=Mock(spec=ServerSession),
        lifespan_context={},
        protocol_version=LATEST_PROTOCOL_VERSION,
        method="tools/call",
    )
    result = asyncio.run(
        server.mcp._handle_call_tool(
            context,
            CallToolRequestParams(
                name="update_tool", arguments={"tool_id": "tool-0001"}
            ),
        )
    )
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert text(result) == (
        "UNSUPPORTED: This server has no tool with that name. "
        "Choose a name from tools/list."
    )


def test_first_speaker_accepts_only_the_documented_choices(vendor) -> None:
    result = call(
        "create_call",
        {"system_prompt": "Synthetic script", "first_speaker": "FIRST_SPEAKER_NOBODY"},
    )
    assert result.is_error
    assert text(result) == (
        "VALIDATION_ERROR: Invalid arguments for create_call; first_speaker "
        "(expected one of FIRST_SPEAKER_AGENT, FIRST_SPEAKER_USER). "
        "Correct the named arguments and retry."
    )
    assert vendor.requests == []


# ---------------------------------------------------------------------------
# AI receptionist disclosure
# ---------------------------------------------------------------------------


def test_intake_prompt_opens_the_greeting_with_the_four_lines() -> None:
    assert has_run(stripped(prompt_text("provision_intake_call")), DISCLOSURE)


@pytest.mark.parametrize("supplied", ["Example Law Group", "  Example \n Law\tGroup  "])
def test_intake_prompt_substitutes_the_firm_name_on_one_line(supplied: str) -> None:
    body = prompt_text("provision_intake_call", {"firm_name": supplied})
    expected = [line.replace("[Firm Name]", "Example Law Group") for line in DISCLOSURE]
    assert has_run(stripped(body), expected)
    assert "[Firm Name]" not in body


def test_intake_prompt_shows_the_script_before_creating_the_call() -> None:
    body = prompt_text("provision_intake_call")
    approval = body.index("ask for approval")
    creation = body.index("create_call(")
    assert approval < creation
    assert 'first_speaker="FIRST_SPEAKER_AGENT"' in body
    assert "collect only the caller's name, callback number" in body
    assert "delete_" not in body


def test_safety_reference_alias_and_readme_carry_the_same_four_lines() -> None:
    safety = resource_text("ultravox://reference/safety")
    assert has_run(stripped(safety), DISCLOSURE)
    assert resource_text("ultravox://security-notes") == safety
    assert "\n".join(DISCLOSURE) in README
    assert server.receptionist_disclosure() == DISCLOSURE


# ---------------------------------------------------------------------------
# Tool review: usage unknown, no edit advice
# ---------------------------------------------------------------------------


def test_tool_review_reports_usage_as_unknown_and_gives_no_edit_advice() -> None:
    body = prompt_text("review_tool_inventory")
    assert "Report usage as unknown" in body
    assert "cannot tell which calls used a tool" in body
    assert "Usage: unknown for each tool." in body
    for stale in (
        "ACTIVE",
        "ORPHANED",
        "IN USE",
        "update description",
        "tighten schema",
        "revised description",
        "recreate",
    ):
        assert stale not in body, stale
    assert set(re.findall(r"`([a-z_]+)\(", body)) == {"list_tools", "get_tool"}
    for name in WRITES | DELETES:
        assert name not in body, name
    assert "up to page_size tools (maximum 200)" in body
    assert "has no cursor" in body
    assert "label the inventory partial" in body


def test_transcript_triage_changes_nothing_and_labels_partial_reads() -> None:
    body = prompt_text("triage_call_transcripts")
    assert set(re.findall(r"`([a-z_]+)\(", body)) == {
        "list_calls",
        "get_call",
        "list_call_messages",
    }
    assert "cursor=<meta.next_cursor>" in body
    assert "label the triage partial" in body
    for name in WRITES | DELETES:
        assert name not in body, name


# ---------------------------------------------------------------------------
# README
# ---------------------------------------------------------------------------


def readme_section(heading: str) -> str:
    return README.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


def first_column(heading: str) -> list[str]:
    return re.findall(r"(?m)^\| `([^`]+)` +\|", readme_section(heading))


def required_group(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    assert match is not None, f"Missing expected pattern {pattern!r}"
    return match[1]


def test_readme_banner_is_line_one_and_the_footer_is_the_last_two_lines() -> None:
    lines = README.splitlines()
    assert lines[0].startswith(
        '<p align="center"><a href="https://rosenadvertising.com/datalink/?'
    )
    assert "utm_campaign=ultravox-mcp" in lines[0]
    footer = [re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line) for line in lines[-2:]]
    assert footer == [
        "Built and maintained by Rosen Advertising.",
        "Ask about hosting with DataLink.",
    ]
    assert "utm_campaign=ultravox-mcp" in lines[-1]


def test_readme_worked_read_replays_within_the_first_150_words(vendor) -> None:
    shown_call = required_group(r"(?s)```text\n(.*?)\n```", README).strip()
    shown_result = json.loads(required_group(r"(?s)```json\n(.*?)\n```", README))
    match = re.fullmatch(r"(\w+)\((\w+)=(\d+)\)", shown_call)
    assert match is not None, shown_call
    name, key, value = match.groups()
    assert name in READS
    result = call(name, {key: int(value)})
    assert not result.is_error
    assert result.structured_content == shown_result
    assert vendor.mutations == []
    title = README.index("# Ultravox MCP server")
    example_end = README.index("```", README.index("```json") + 7) + 3
    assert title < README.index("```text")
    assert len(README[:example_end].split()) <= 150


def test_readme_tables_and_scope_line_match_the_registry() -> None:
    assert set(first_column("Tools")) == READS | WRITES | DELETES
    assert len(first_column("Tools")) == len(READS | WRITES | DELETES)
    assert set(first_column("Prompts")) == set(PROMPTS)
    assert set(first_column("Resources")) == set(RESOURCES)
    classes = dict(
        re.findall(r"(?m)^\| `(\w+)` +\| ([RWD]) +\|", readme_section("Tools"))
    )
    assert {name for name, value in classes.items() if value == "R"} == READS
    assert {name for name, value in classes.items() if value == "W"} == WRITES
    assert {name for name, value in classes.items() if value == "D"} == DELETES
    assert (
        f"**{len(classes)} live tools** ({len(READS)} read · {len(WRITES)} write · "
        f"{len(DELETES)} delete · 0 unavailable) · **{len(PROMPTS)} prompts** · "
        f"**{len(RESOURCES)} resources**"
    ) in README
    safety = readme_section("Safety")
    rows = re.findall(
        r"(?m)^\| (`[^|]+) \| (true|false) +\| (true|false) +\| "
        r"(true|false) +\| (true|false) +\|",
        safety,
    )
    documented = {
        name: tuple(value == "true" for value in values)
        for names, *values in rows
        for name in re.findall(r"`(\w+)`", names)
    }
    assert documented == EXPECTED_HINTS


def test_readme_has_the_four_client_snippets_in_order() -> None:
    section = readme_section("Connect a client")
    headings = re.findall(r"(?m)^### (.+)$", section)
    assert len(headings) == 4
    assert headings[:3] == ["Claude Desktop", "Claude Code", "Cursor"]
    # The fourth client is the one configured in TOML, checked below.
    assert "```toml" in section.split(f"### {headings[3]}", 1)[1]
    command = "uv run --locked --directory /absolute/path/to/ultravox-mcp ultravox-mcp"
    assert f"claude mcp add ultravox -- {command}" in section
    blocks = [
        json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", section, re.S)
    ]
    assert len(blocks) == 2 and blocks[0] == blocks[1]
    entry = blocks[0]["mcpServers"]["ultravox"]
    assert " ".join([entry["command"], *entry["args"]]) == command
    toml = required_group(r"(?s)```toml\n(.*?)\n```", section)
    assert toml.splitlines()[0] == "[mcp_servers.ultravox]"
    assert 'command = "uv"' in toml
    assert json.loads(required_group(r"(?m)^args = (.*)$", toml)) == entry["args"]


def test_version_is_in_sync_across_package_lockfile_and_server() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    versions = {
        "pyproject": required_group(r'(?m)^version = "([^"]+)"', pyproject),
        "lock": required_group(r'name = "ultravox-mcp"\nversion = "([^"]+)"', lock),
        "package": ultravox_mcp.__version__,
        "server": server.mcp.version,
    }
    assert set(versions.values()) == {"0.3.0"}, versions
    assert "## 0.3.0" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The shared contract can fail on this server
# ---------------------------------------------------------------------------


def contract_failure(rule: str):
    """The contract's assertion, which the in-memory client raises inside a group."""
    return pytest.RaisesGroup(
        pytest.RaisesExc(AssertionError, match=re.escape(rule)),
        flatten_subgroups=True,
    )


def test_contract_goes_red_when_a_hint_is_missing(gold_adapter, monkeypatch) -> None:
    tool = server.mcp._tool_manager.get_tool("delete_call")
    monkeypatch.setattr(tool, "annotations", None)
    with contract_failure("C-03 delete_call"):
        asyncio.run(contract.run_contract(gold_adapter))


def test_contract_goes_red_for_a_registered_placeholder(
    gold_adapter, monkeypatch
) -> None:
    tool = server.mcp._tool_manager.get_tool("get_tool")
    monkeypatch.setattr(tool, "description", "UNAVAILABLE: no endpoint.")
    with contract_failure("C-12 get_tool"):
        asyncio.run(contract.run_contract(gold_adapter))


def test_contract_goes_red_when_an_error_repeats_vendor_text(
    gold_adapter, monkeypatch
) -> None:
    monkeypatch.setattr(
        client_module, "_safe_vendor_reason", lambda resp: resp.json()["detail"] + "."
    )
    with contract_failure("C-13 logs/errors"):
        asyncio.run(contract.run_contract(gold_adapter))


def test_shared_contract_body_is_the_pinned_revision() -> None:
    data = Path(contract.__file__).read_bytes()
    _, marker, body = data.partition(b"# ----- Shared contract below this line -----\n")
    assert marker and body.startswith(b"DIGESTS =")
    assert sha256(body).hexdigest() == (
        "7c350d7b9ab90aa163e6f971b3d1e1d46532f301ef8c30174afccd96fc092b1c"
    )


# ---------------------------------------------------------------------------
# Repository hygiene
# ---------------------------------------------------------------------------

SKIPPED_PARTS = {"__pycache__", "node_modules", "build", "dist"}


def repository_files() -> list[Path]:
    files = []
    for path in sorted(ROOT.rglob("*")):
        parts = path.relative_to(ROOT).parts
        if not path.is_file() or path.name == "uv.lock" or parts[0] == ".git":
            continue
        if any(part in SKIPPED_PARTS or part.endswith(".egg-info") for part in parts):
            continue
        if any(part.startswith(".") for part in parts[:-1]) and parts[0] != ".github":
            continue
        files.append(path)
    return files


def blocked_tokens(line: str) -> bool:
    words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", line.lower())
    tokens = set(words) | {
        " ".join(pair) for pair in zip(words, words[1:], strict=False)
    }
    tokens.update(re.sub(r"\d+", "#", word) for word in words)
    tokens.update(re.findall(r"[a-z]+", line.lower()))
    tokens.update(re.findall(r"[a-z]+/", line.lower()))
    return any(
        sha256(token.encode()).hexdigest() in contract.DIGESTS for token in tokens
    )


def test_repository_files_carry_no_internal_labels() -> None:
    contract_file = Path(contract.__file__).resolve()
    client_setup = readme_section("Connect a client")
    findings = []
    files = repository_files()
    assert len(files) > 20
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        try:
            body = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate([relative, *body.splitlines()]):
            # The shared contract spells out the generic patterns it bans.
            pattern_hit = path != contract_file and contract.BANNED.search(line)
            # One MCP client shares its name with a blocked word; it may be
            # named only inside the README client setup section.
            allowed = relative == "README.md" and line in client_setup.splitlines()
            if pattern_hit or (blocked_tokens(line) and not allowed):
                findings.append(f"{relative}:{number}")
    assert not findings, "\n".join(findings)
