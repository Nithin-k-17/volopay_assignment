"""End-to-end check of the MCP endpoint, the way Claude calls it. Usage: python tests/mcp_smoke.py [base_url] [token]"""
import asyncio, json, sys
from mcp import Client

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
TOKEN = sys.argv[2] if len(sys.argv) > 2 else "demo-volopay"

def show(label, res):
    text = res.content[0].text if res.content else ""
    print(f"--- {label} (error={res.is_error if hasattr(res,'is_error') else res.isError})")
    print(text[:700])

async def main():
    async with Client(f"{BASE}/mcp/{TOKEN}") as c:
        tools = await c.list_tools()
        print("tools:", [t.name for t in tools.tools])
        r = await c.call_tool("create_invoice", {
            "client_name": "Acme Corp", "client_email": "ap@acme.example",
            "items": [{"description": "UI design", "quantity": 12, "unit_price": 2500},
                      {"description": "Logo", "quantity": 1, "unit_price": 5000}],
            "tax_rate": 18, "due_in_days": 10})
        show("create", r)
        num = json.loads(r.content[0].text)["number"]
        show("update", await c.call_tool("update_invoice", {"invoice_number": num, "discount": 1000, "notes": "Thank you!"}))
        show("status", await c.call_tool("set_invoice_status", {"invoice_number": num, "status": "sent"}))
        show("list overdue", await c.call_tool("list_invoices", {"status": "overdue"}))
        show("reminder", await c.call_tool("record_reminder", {"invoice_number": "INV-0002", "message": "Hi Kavya, gentle reminder...", "channel": "whatsapp"}))
        show("bad invoice", await c.call_tool("get_invoice", {"invoice_number": "INV-9999"}))
        show("bad items", await c.call_tool("create_invoice", {"client_name": "X", "items": []}))
    async with Client(f"{BASE}/mcp/wrong-token") as c:
        show("bad token", await c.call_tool("list_invoices", {}))

asyncio.run(main())
