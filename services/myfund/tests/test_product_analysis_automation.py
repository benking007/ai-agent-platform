"""Stock research shortcuts are mounted without widening write permissions."""
from types import SimpleNamespace

from app.automation_orchestrator import _child_tools_for_assignment
from app.automation_policy import (
    AUTOMATION_CHILD_DENIED_TOOLS,
    AUTOMATION_CHILD_TOOLS,
    AUTOMATION_TOOL_GROUPS,
    child_tools_for,
    report_writer_tools_for,
)


def test_research_tools_mounted_for_stock_assignments_and_report_writer():
    groups = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
    tools = {"product_analysis", "product_analysis_section"}
    mounted = _child_tools_for_assignment(
        {"objective": "研究600570股票的基本面与估值"}, SimpleNamespace(tool_groups=groups),
    )
    assert tools <= set(mounted)
    assert tools <= set(report_writer_tools_for(groups))
    assert tools <= set(AUTOMATION_CHILD_TOOLS)
    assert not tools & AUTOMATION_CHILD_DENIED_TOOLS
    assert len(AUTOMATION_CHILD_TOOLS) == len(set(AUTOMATION_CHILD_TOOLS))


def test_research_schema_respects_gateway_switch():
    groups = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
    groups["general_data_web"] = False
    tools = {"product_analysis", "product_analysis_section"}
    assert not tools & set(child_tools_for(groups))
    assert not tools & set(_child_tools_for_assignment(
        {"objective": "股票研究", "suggested_tools": list(tools)}, SimpleNamespace(tool_groups=groups),
    ))


def test_non_stock_assignment_does_not_receive_research_schemas_by_default():
    groups = dict.fromkeys(AUTOMATION_TOOL_GROUPS, True)
    mounted = _child_tools_for_assignment(
        {"objective": "检查伦敦金最新价格"}, SimpleNamespace(tool_groups=groups),
    )
    assert "product_analysis" not in mounted
    assert "product_analysis_section" not in mounted


def test_research_tools_are_initially_available_in_large_authorized_catalog():
    from app.agent_runtime import _tools_payload
    from app.mybot_request_context import MybotRequestContext

    names = ["product_analysis", "product_analysis_section"]
    tools = _tools_payload(names)
    # A large authorised catalog triggers schema discovery, rather than sending
    # every long-tail definition in the first model request.
    tools.extend({"type": "function", "function": {
        "name": f"other_read_{i}", "description": "Long-tail data contract " * 100,
        "parameters": {"type": "object", "properties": {}},
    }} for i in range(80))
    context = MybotRequestContext(tools, token_limit=32000, prompt="分析600570")
    assert context.discoverable is True
    mounted = {tool["function"]["name"] for tool in context.payload()}
    assert set(names) <= mounted
    # Core ordering never manufactures an unauthorised schema.
    context = MybotRequestContext([], token_limit=32000, prompt="分析股票")
    assert not set(names) & {tool["function"]["name"] for tool in context.payload()}
