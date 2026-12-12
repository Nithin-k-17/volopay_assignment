"""Creates the public demo account with ~6 months of realistic history (only if it doesn't exist).

Demo login:     demo@dueflow.app / dueflow-demo
Demo MCP URL:   {BASE_URL}/mcp/demo-volopay
"""
import os
from datetime import date, datetime, timedelta

from sqlalchemy import select

from . import services as svc
from .db import Event, SessionLocal, User

DEMO_EMAIL = "demo@dueflow.app"
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "dueflow-demo")
DEMO_TOKEN = os.environ.get("DEMO_MCP_TOKEN", "demo-volopay")

# (client, email, items, issued_days_ago, due_days, outcome, paid_after_days, views, via)
HISTORY = [
    ("Brightline Foods Pvt Ltd", "accounts@brightline.example",
     [("Brand identity – logo + guidelines", 1, 45000)], 170, 15, "paid", 9, 3, "claude"),
    ("Orbit Analytics", "finance@orbit.example",
     [("Analytics dashboard – discovery sprint", 1, 30000)], 150, 15, "paid", 12, 2, "web"),
    ("Kavya Rao", "kavya@example.com",
     [("Website copy review (hours)", 6, 1500)], 140, 14, "paid", 31, 4, "claude"),
    ("Brightline Foods Pvt Ltd", "accounts@brightline.example",
     [("Packaging design – 4 SKUs", 4, 9000)], 118, 15, "paid", 7, 2, "claude"),
    ("Zenith Fintech", "accounts@zenith.example",
     [("Onboarding flow UX audit", 1, 38000)], 95, 15, "paid", 14, 3, "claude"),
    ("Orbit Analytics", "finance@orbit.example",
     [("Dashboard UI design (hours)", 24, 2000), ("Design system handoff", 1, 8000)], 75, 15, "paid", 20, 5, "claude"),
    ("Northwind Traders", "ap@northwind.example",
     [("Social media retainer – October", 1, 30000)], 44, 15, "paid", 18, 2, "web"),
    ("Zenith Fintech", "accounts@zenith.example",
     [("Landing page design", 1, 25000), ("Revisions (hours)", 4, 1500)], 16, 15, "paid", 9, 2, "claude"),
    ("Kavya Rao", "kavya@example.com",
     [("Blog illustrations", 3, 3000)], 32, 14, "sent", None, 2, "claude"),
    ("Northwind Traders", "ap@northwind.example",
     [("Social media retainer – November", 1, 30000)], 26, 15, "sent", None, 0, "web"),
    ("Orbit Analytics", "finance@orbit.example",
     [("Mobile app UI – phase 1 (hours)", 30, 2000)], 6, 15, "sent", None, 2, "claude"),
    ("Brightline Foods Pvt Ltd", "accounts@brightline.example",
     [("Festive campaign creatives", 8, 3500)], 3, 15, "sent", None, 0, "claude"),
    ("Northwind Traders", "ap@northwind.example",
     [("Social media retainer – December", 1, 30000)], 0, 15, "draft", None, 0, "web"),
]


def _at(days_ago: int, hour: int = 11) -> datetime:
    return datetime.combine(date.today() - timedelta(days=days_ago), datetime.min.time()) + timedelta(hours=hour)


def seed_demo() -> None:
    with SessionLocal() as db:
        if db.scalars(select(User).where(User.email == DEMO_EMAIL)).first():
            return
        user = User(email=DEMO_EMAIL, password_hash=svc.hash_password(DEMO_PASSWORD),
                    business_name="Nithin Kandi Studio",
                    business_address="Tirupati, Andhra Pradesh, India",
                    gstin="37ABCDE1234F1Z5", upi_id="nithinstudio@okicici", mcp_token=DEMO_TOKEN)
        db.add(user)
        db.commit()

        for client, email, items, ago, due_days, outcome, paid_after, views, via in HISTORY:
            issue = date.today() - timedelta(days=ago)
            inv = svc.create_invoice(
                db, user, client_name=client, client_email=email, actor=via,
                items=[{"description": d, "quantity": q, "unit_price": p} for d, q, p in items],
                tax_rate=0 if client == "Kavya Rao" else 18,
                issue_date=issue.isoformat(), due_date=(issue + timedelta(days=due_days)).isoformat())
            inv.events[0].at = _at(ago, 10)
            inv.created_at = inv.updated_at = _at(ago, 10)
            if outcome in ("sent", "paid"):
                inv.status = "sent"
                db.add(Event(invoice=inv, actor="you", kind="sent", detail="Marked as sent to client", at=_at(ago, 12)))
            if views:
                inv.view_count = views
                inv.last_viewed_at = _at(max(ago - 1, 0), 16)
                db.add(Event(invoice=inv, actor="client", kind="viewed",
                             detail="Client opened the invoice for the first time", at=_at(max(ago - 1, 0), 16)))
            if outcome == "sent" and svc.effective_status(inv) == "overdue" and client == "Kavya Rao":
                db.add(Event(invoice=inv, actor="claude", kind="reminder",
                             detail=f"Reminder via whatsapp: Hi Kavya, hope the launch went well! A gentle nudge "
                                    f"that {inv.number} for the blog illustrations is now due. Link: "
                                    f"{svc.public_url(inv)}. Thanks!", at=_at(5, 18)))
            if outcome == "paid":
                inv.status = "paid"
                inv.paid_at = _at(ago - paid_after, 15)
                db.add(Event(invoice=inv, actor="you", kind="paid", detail="Payment received 🎉",
                             at=inv.paid_at))
            db.commit()
