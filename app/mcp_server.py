"""MCP server: the plug between the customer's own Claude and Dueflow.

Claude does the thinking (reading a chat, a timesheet or an email, working out line items,
writing reminder messages). These tools only store, compute and serve. No AI in here.

Each user gets a private connector URL: {BASE_URL}/mcp/<their-token>
"""
import contextvars
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from . import services as svc
from .db import SessionLocal, User, now

current_token: contextvars.ContextVar[str | None] = contextvars.ContextVar("dueflow_token", default=None)

mcp = MCPServer(
    name="Dueflow",
    instructions=(
        "Dueflow is the user's invoicing and payment-collection app. Use it to create GST-ready "
        "invoices, check who owes money, and keep invoice status up to date. Amounts are numbers "
        "in the invoice currency (INR by default). tax_rate is the GST percentage (18 for most "
        "services, 0 if the user is not GST registered). After creating or changing an invoice, "
        "share the edit_url with the user so they can review it, and the public_url when they "
        "want to send it to the client. When asked to chase payments, call list_invoices with "
        "status 'overdue', write the reminder yourself, then call record_reminder. For 'how am I doing' "
        "questions use get_insights, and use list_clients to judge how reliable a client is."
    ),
)


class LineItem(BaseModel):
    description: str = Field(description="What was delivered, e.g. 'Logo design – 3 concepts'")
    quantity: float = Field(default=1, description="Hours, units or 1 for a fixed fee")
    unit_price: float = Field(description="Price per unit, before tax, in the invoice currency")


def _user(db) -> User:
    token = current_token.get()
    user = db.scalars(select(User).where(User.mcp_token == token)).first() if token else None
    if not user:
        raise svc.DueflowError(
            "This connector link is not valid. Copy your personal MCP URL from Dueflow → Connect Claude.")
    user.last_mcp_at = now()
    user.mcp_calls = (user.mcp_calls or 0) + 1
    db.commit()
    return user


@mcp.tool(title="Set business profile")
def set_business_profile(business_name: str | None = None, business_address: str | None = None,
                         gstin: str | None = None, upi_id: str | None = None,
                         phone: str | None = None) -> dict:
    """Save the user's own business details that appear on every invoice (the 'From' block).
    upi_id (e.g. name@okhdfcbank) puts a scan-to-pay UPI QR code on INR invoices.
    Only pass the fields you want to change."""
    with SessionLocal() as db:
        user = _user(db)
        for field, value in {"business_name": business_name, "business_address": business_address,
                             "gstin": gstin, "upi_id": upi_id, "phone": phone}.items():
            if value is not None:
                setattr(user, field, value.strip().upper() if field == "gstin" else value.strip())
        db.commit()
        return {"saved": True, "business_name": user.business_name, "gstin": user.gstin,
                "upi_id": user.upi_id, "settings_url": f"{svc.BASE_URL}/settings"}


@mcp.tool(title="Create invoice")
def create_invoice(client_name: str, items: list[LineItem], client_email: str = "",
                   client_address: str = "", client_gstin: str = "", tax_rate: float = 18.0,
                   discount: float = 0.0, currency: str = "INR", due_in_days: int = 15,
                   due_date: str | None = None, issue_date: str | None = None,
                   notes: str = "") -> dict:
    """Create a new draft invoice in Dueflow. Work out the line items from what the user tells you
    (chat, timesheet, email, contract) and pass them here. Dates are YYYY-MM-DD. discount is a flat
    amount taken off before tax. notes can hold payment terms or a thank-you line.
    Returns the invoice with an edit_url (for the user) and a public_url (for their client)."""
    with SessionLocal() as db:
        user = _user(db)
        inv = svc.create_invoice(
            db, user, actor="claude", client_name=client_name, items=items,
            client_email=client_email, client_address=client_address, client_gstin=client_gstin,
            tax_rate=tax_rate, discount=discount, currency=currency, due_in_days=due_in_days,
            due_date=due_date, issue_date=issue_date, notes=notes)
        result = svc.invoice_dict(inv, full=True)
        if not user.business_name:
            result["tip"] = ("The user's business profile is empty. Ask for their business name, "
                             "GSTIN and UPI ID, then call set_business_profile.")
        return result


@mcp.tool(title="List invoices")
def list_invoices(status: Literal["all", "draft", "sent", "unpaid", "overdue", "paid", "void"] = "all",
                  client: str = "") -> dict:
    """List the user's invoices, newest first. 'unpaid' = sent or overdue. client filters by a
    part of the client's name. Also returns headline totals (in INR)."""
    with SessionLocal() as db:
        user = _user(db)
        invs = svc.list_invoices(db, user, status=status, client=client)
        s = svc.summary(db, user)
        return {
            "invoices": [svc.invoice_dict(i) for i in invs[:50]],
            "count": len(invs),
            "outstanding_total": svc.fmt_money(s["outstanding"]),
            "overdue_total": svc.fmt_money(s["overdue"]),
            "paid_this_month": svc.fmt_money(s["paid_this_month"]),
            "dashboard_url": f"{svc.BASE_URL}/overview",
        }


@mcp.tool(title="Get invoice")
def get_invoice(invoice_number: str) -> dict:
    """Get one invoice in full (line items, totals, client details, whether the client has opened
    it, and its activity history). invoice_number looks like INV-0007."""
    with SessionLocal() as db:
        user = _user(db)
        return svc.invoice_dict(svc.find_invoice(db, user, invoice_number), full=True)


@mcp.tool(title="Update invoice")
def update_invoice(invoice_number: str, client_name: str | None = None,
                   client_email: str | None = None, client_address: str | None = None,
                   client_gstin: str | None = None, items: list[LineItem] | None = None,
                   tax_rate: float | None = None, discount: float | None = None,
                   currency: str | None = None, issue_date: str | None = None,
                   due_date: str | None = None, notes: str | None = None) -> dict:
    """Change an existing invoice. Only pass the fields to change. If you pass items, it replaces
    ALL line items, so include the unchanged ones too (call get_invoice first)."""
    with SessionLocal() as db:
        user = _user(db)
        inv = svc.find_invoice(db, user, invoice_number)
        if inv.status == "paid":
            raise svc.DueflowError(f"{inv.number} is already paid and locked. Set its status back "
                                   "to 'sent' first if it really needs to change.")
        changes = {k: v for k, v in {
            "client_name": client_name, "client_email": client_email,
            "client_address": client_address, "client_gstin": client_gstin, "items": items,
            "tax_rate": tax_rate, "discount": discount, "currency": currency,
            "issue_date": issue_date, "due_date": due_date, "notes": notes}.items() if v is not None}
        changed = svc.update_invoice(db, inv, changes, actor="claude")
        db.refresh(inv)
        return {"changed": changed or "nothing (values were the same)", **svc.invoice_dict(inv, full=True)}


@mcp.tool(title="Set invoice status")
def set_invoice_status(invoice_number: str, status: Literal["draft", "sent", "paid", "void"]) -> dict:
    """Move an invoice through its life: 'sent' once it has gone to the client (due-date tracking
    starts), 'paid' when money arrives, 'void' to cancel, 'draft' to take it back."""
    with SessionLocal() as db:
        user = _user(db)
        inv = svc.find_invoice(db, user, invoice_number)
        svc.set_status(db, inv, status, actor="claude")
        return svc.invoice_dict(inv)


@mcp.tool(title="Record payment reminder")
def record_reminder(invoice_number: str, message: str,
                    channel: Literal["email", "whatsapp", "call", "other"] = "email") -> dict:
    """Log a payment reminder on the invoice's timeline after you have written it for the user, so
    Dueflow keeps the full collection history. Also marks a draft invoice as sent."""
    with SessionLocal() as db:
        user = _user(db)
        inv = svc.find_invoice(db, user, invoice_number)
        if inv.status == "draft":
            svc.set_status(db, inv, "sent", actor="claude")
        svc.log(db, inv, "claude", "reminder", f"Reminder via {channel}: {message[:1500]}")
        db.commit()
        return {"logged": True, "invoice": svc.invoice_dict(inv),
                "whatsapp_share_link": svc.whatsapp_link(inv)}


@mcp.tool(title="Business insights")
def get_insights() -> dict:
    """The user's money health in one call: amount waiting to be collected, overdue, collection
    health %, unpaid money by age, invoiced vs collected per month, and Dueflow's prioritised
    'next best actions'. Use it for questions like 'how is my business doing?' or 'what should
    I do today?'. Explain the numbers in plain words and suggest next steps."""
    from . import insights as ins
    with SessionLocal() as db:
        user = _user(db)
        invs = svc.list_invoices(db, user)
        s = svc.summary(db, user)
        return {
            "outstanding": svc.fmt_money(s["outstanding"]), "overdue": svc.fmt_money(s["overdue"]),
            "paid_this_month": svc.fmt_money(s["paid_this_month"]),
            "collection_health_percent": ins.health_score(invs),
            "unpaid_by_age": [{"bucket": a["label"], "amount": svc.fmt_money(a["amount"]), "invoices": a["count"]}
                              for a in ins.aging(invs)],
            "last_6_months": [{"month": m["key"], "invoiced": svc.fmt_money(m["billed"]),
                               "collected": svc.fmt_money(m["paid"])} for m in ins.monthly_series(invs)],
            "next_best_actions": [{"do": a["title"], "why": a["hint"]} for a in ins.next_actions(invs, user)],
            "overview_url": f"{svc.BASE_URL}/overview",
        }


@mcp.tool(title="List clients")
def list_clients() -> dict:
    """Every client with total billed, unpaid amount, average days to pay, and a 0-100 reliability
    score from their real payment history (Reliable / Watch / Risky). Use it to answer 'who pays
    late?', to pick a reminder tone, or to reuse a client's email when creating an invoice."""
    from . import insights as ins
    with SessionLocal() as db:
        user = _user(db)
        clients = ins.client_stats(svc.list_invoices(db, user))
        return {"clients": [{
            "name": c["name"], "email": c["email"], "reliability_score": c["score"], "grade": c["grade"],
            "billed": svc.fmt_money(c["billed"]), "unpaid": svc.fmt_money(c["unpaid"]),
            "average_days_to_pay": c["avg_days"], "overdue_invoices": c["overdue"], "invoices": c["invoices"],
        } for c in clients], "clients_url": f"{svc.BASE_URL}/clients"}


# Ready-made prompts: they show up in Claude's prompt menu once the connector is added.
@mcp.prompt(title="Invoice from my notes")
def invoice_from_notes(client: str, work_notes: str) -> str:
    """Turn rough work notes or a timesheet into a Dueflow invoice."""
    return (f"Create a Dueflow invoice for {client} from these notes. Work out clear line items with "
            f"quantities and rates, use 18% GST unless the notes say otherwise, due in 15 days. Use the "
            f"client's email from list_clients if they already exist. Show me the result and the edit link.\n\n"
            f"Notes:\n{work_notes}")


@mcp.prompt(title="Chase late payments")
def chase_late_payments() -> str:
    """Find overdue invoices and draft reminders with the right tone for each client."""
    return ("Using Dueflow: call list_invoices with status 'overdue' and list_clients. For each overdue "
            "invoice write a short WhatsApp reminder. Be friendly for Reliable clients, firm for Watch, "
            "and clear about next steps for Risky. Include the invoice link. Show me all drafts, and after I "
            "approve, log each one with record_reminder.")


@mcp.prompt(title="Weekly money check-in")
def weekly_checkin() -> str:
    """A quick founder-style review of cash flow and what to do this week."""
    return ("Using Dueflow, call get_insights and give me a 5-line weekly money check-in: what came in, "
            "what's pending, what's late, my collection health, and the top 3 actions for this week.")


def build_mcp_asgi():
    """Streamable-HTTP MCP app. Stateless + JSON responses: works behind any host/proxy."""
    return mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


class TokenRouter:
    """Routes /mcp/<token> to the MCP app, remembering the token for the tools above."""

    def __init__(self, mcp_app):
        self.mcp_app = mcp_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.mcp_app(scope, receive, send)
        # mounted at /mcp: strip the mount prefix to get "/<token>" (Starlette versions differ)
        path = scope.get("path", "")
        root = scope.get("root_path", "")
        if root and path.startswith(root):
            path = path[len(root):]
        if path.startswith("/mcp/"):
            path = path[4:]
        parts = [p for p in path.split("/") if p]
        token = parts[0] if parts else None
        scope = dict(scope)
        scope["path"] = "/mcp"
        scope["raw_path"] = b"/mcp"
        scope["root_path"] = ""
        reset = current_token.set(token)
        try:
            await self.mcp_app(scope, receive, send)
        finally:
            current_token.reset(reset)
