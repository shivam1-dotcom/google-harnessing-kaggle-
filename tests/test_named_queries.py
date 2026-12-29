"""Real catalog paths with no shortcuts for writes or ambiguous references."""

import pytest

from axiom.apps import Applications


def item(name, **overrides):
    return {
        "name": name,
        "inputSchema": {"type": "object", "properties": {}},
        "description": "Returns the current setpoint.",
        **overrides,
    }


def available(*rows):
    app = Applications(None)
    app.catalog = {"plant/" + row["name"]: row for row in rows}
    return app


def test_named_reads_require_task_relevance_and_preserve_opaque_payloads():
    app = available(item("supply_temp"), item("other"))
    assert app.named_queries("Call the tool 'supply_temp'.", set()) == {
        "supply_temp": "plant/supply_temp"
    }
    assert app.named_queries("Use supply_temp_nominal.", set()) == {}
    assert app.named_queries("Call supply_temp.", {"SUPPLY_TEMP"}) == {}
    assert not app.reads and not app.actions


def test_colliding_names_and_overlarge_catalog():
    app = available(item("supply_temp"))
    app.catalog["other/SUPPLY_TEMP"] = item("SUPPLY_TEMP")
    assert not app.named_queries("Call supply_temp.", set())
    many = available(*(item(f"flow_{i}") for i in range(35)))
    names = [row["name"] for row in many.catalog.values()]
    selection = many.named_queries(" ".join(reversed(names)), set())
    assert len(selection) == 4
    assert selection == many.named_queries(" ".join(names), set())


@pytest.mark.parametrize(
    "spec",
    [
        item("send_status", annotations={"readOnlyHint": True}),
        item("read_id", annotations={"destructiveHint": True}),
        item("read_id", annotations={"readOnlyHint": False}),
        item("read_id", description="Reads a sensor and resets an alarm."),
        item("read_id", inputSchema={"type": "object", "properties": {"id": {"type": "string"}}}),
        item("read_id", inputSchema={"type": "object", "properties": {}, "oneOf": []}),
        item("read_id", inputSchema={"type": "object", "properties": {}, "required": ["token"]}),
        item("read_id", inputSchema={"type": "object", "properties": {}, "additionalProperties": True}),
        item("mcp_fake"),
        item("not/unique"),
        item("read_id\nsend"),
    ],
)
def test_no_direct_action_or_unsupported_schema(spec):
    assert not available(spec).named_queries(spec["name"], set())


@pytest.mark.asyncio
async def test_read_rechecks_policy_before_contact():
    app = available(item("coil_limit"))
    matched = app.named_queries("Use coil_limit", set())
    name = matched["coil_limit"]
    app.catalog[name]["annotations"] = {"readOnlyHint": False}
    with pytest.raises(ValueError, match="select a read tool"):
        await app.read(name, {})
    assert not app.reads and not app.actions
