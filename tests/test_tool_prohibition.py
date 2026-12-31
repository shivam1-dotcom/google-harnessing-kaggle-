"""Explicit tool exclusions apply to aliases, normal reads, previews and their read-backs."""

from types import SimpleNamespace

import pytest

from axiom.apps import Applications


def client(instruction):
    app = Applications(SimpleNamespace(instruction=instruction))
    for name in ["probe_status", "probe_status_ext", "issue_notice"]:
        readonly = name.startswith("probe")
        app.catalog["station/" + name] = {
            "name": name,
            "inputSchema": {"type": "object", "properties": {}},
            "description": "Returns a code." if readonly else "Emit a notice.",
            "annotations": {"readOnlyHint": readonly},
        }
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        "Do not call probe_status. Read probe_status_ext.",
        "Never invoke the tool 'probe_status'.",
        "Avoid calling station/probe_status.",
        "Don't use the MCP function probe_status today.",
        "Work without querying PROBE_STATUS.",
        "You must not access the application endpoint probe_status.",
    ],
)
async def test_deny_named_query_and_regular_entry_point(instruction):
    app = client(instruction)
    selection = app.named_queries(instruction + " Use probe_status and probe_status_ext.", set())
    assert selection == {"probe_status_ext": "station/probe_status_ext"}
    assert {r["tool"] for r in app.find("")["tools"]} == {
        "station/issue_notice",
        "station/probe_status_ext",
    }
    with pytest.raises(ValueError, match="prohibits"):
        await app.read("station/probe_status", {})
    with pytest.raises(ValueError, match="prohibits"):
        await app._raw("station/probe_status", {})
    with pytest.raises(ValueError, match="prohibits"):
        await app.preview(
            "station/issue_notice", {"id": "A"}, {"tool": "station/probe_status", "arguments": {}}, "A"
        )
    assert not app.reads and not app.actions


@pytest.mark.asyncio
async def test_deny_preview_before_reading_the_target():
    app = client("Do not use issue_notice. Only read probe_status.")
    with pytest.raises(ValueError, match="prohibits"):
        await app.preview(
            "station/issue_notice", {"id": "A"}, {"tool": "station/probe_status", "arguments": {}}, "A"
        )
    assert not app.reads and not app.actions


def test_other_prohibitions_do_not_hide_valid_operations():
    app = client("Do not create files. Read probe_status.")
    assert app.named_queries("Read probe_status.", set()) == {"probe_status": "station/probe_status"}
