"""Calls the MCP tools the same way Claude does (in-process client)."""
import json

import anyio
import pytest
from mcp import Client

from app.mcp_server import current_token, mcp


async def _call(token, tool, args):
    current_token.set(token)
    async with Client(mcp) as c:
        res = await c.call_tool(tool, args)
        text = res.content[0].text
        return res.is_error, (text if res.is_error else json.loads(text))


def call(token, tool, args=None):
    return anyio.run(_call, token, tool, args or {})


def test_tools_are_listed(client):
    async def names():
        async with Client(mcp) as c:
            return {t.name for t in (await c.list_tools()).tools}
    assert {"create_invoice", "update_invoice", "list_invoices", "get_invoice", "set_invoice_status",
            "record_reminder", "get_insights", "list_clients", "set_business_profile"} <= anyio.run(names)


def test_claude_creates_updates_and_settles_an_invoice(client):
    err, inv = call("demo-volopay", "create_invoice", {
        "client_name": "Acme Corp", "client_email": "ap@acme.dev",
        "items": [{"description": "UI design", "quantity": 12, "unit_price": 2500}], "tax_rate": 18})
    assert not err and inv["status"] == "draft" and inv["total"] == 35400
    err, upd = call("demo-volopay", "update_invoice", {"invoice_number": inv["number"], "discount": 1000})
    assert not err and upd["total"] == 34220 and "discount" in upd["changed"]
    err, st = call("demo-volopay", "set_invoice_status", {"invoice_number": inv["number"], "status": "paid"})
    assert st["status"] == "paid"
    err, msg = call("demo-volopay", "update_invoice", {"invoice_number": inv["number"], "notes": "x"})
    assert err and "locked" in msg


def test_insights_and_clients(client):
    err, ins = call("demo-volopay", "get_insights")
    assert not err and 0 <= ins["collection_health_percent"] <= 100 and len(ins["last_6_months"]) == 6
    err, cl = call("demo-volopay", "list_clients")
    assert not err and cl["clients"] and all(0 <= c["reliability_score"] <= 100 for c in cl["clients"])


@pytest.mark.parametrize("token,tool,args,needle", [
    ("bad-token", "list_invoices", {}, "not valid"),
    ("demo-volopay", "get_invoice", {"invoice_number": "INV-9999"}, "No invoice"),
    ("demo-volopay", "create_invoice", {"client_name": "X", "items": []}, "at least one line item"),
    ("demo-volopay", "create_invoice", {"client_name": "X", "items": [{"description": "a", "unit_price": 1}],
                                        "issue_date": "2021-01-01", "due_date": "2020-01-01"}, "before issue_date"),
])
def test_helpful_errors_reach_claude(client, token, tool, args, needle):
    err, msg = call(token, tool, args)
    assert err and needle in msg
