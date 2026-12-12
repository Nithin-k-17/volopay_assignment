"""Business logic shared by the web app and the MCP server. Plain code, no AI."""
import hashlib
import hmac
import os
from datetime import date, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Event, Invoice, User, now

BASE_URL = (os.environ.get("BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL")
            or "http://localhost:8000").rstrip("/")
CURRENCY_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "SGD": "S$", "AED": "AED "}
EDITABLE_FIELDS = (
    "client_name", "client_email", "client_address", "client_gstin",
    "tax_rate", "discount", "currency", "issue_date", "due_date", "notes",
)


try:  # lets the MCP SDK pass our message through to Claude instead of a generic error
    from mcp.server.mcpserver.exceptions import ToolError as _Base
except ImportError:  # pragma: no cover
    _Base = Exception


class DueflowError(_Base, ValueError):
    """A user-facing problem (bad input, unknown invoice). The message is shown to Claude/the user."""


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(digest.hex(), digest_hex)


# ---------- money ----------

def fmt_money(amount: float, currency: str = "INR") -> str:
    sym = CURRENCY_SYMBOLS.get(currency, currency + " ")
    neg = amount < 0
    amount = abs(round(amount, 2))
    whole, frac = f"{amount:.2f}".split(".")
    if currency == "INR" and len(whole) > 3:  # Indian grouping: 12,34,567
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    else:
        whole = f"{int(whole):,}"
    out = f"{sym}{whole}" + (f".{frac}" if frac != "00" else "")
    return f"-{out}" if neg else out


def clean_items(items) -> list[dict]:
    if not items:
        raise DueflowError("An invoice needs at least one line item.")
    out = []
    for raw in items:
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        desc = str(raw.get("description", "")).strip()
        if not desc:
            continue
        try:
            qty = float(raw.get("quantity", 1) or 0)
            price = float(raw.get("unit_price", 0) or 0)
        except (TypeError, ValueError):
            raise DueflowError(f"Line item '{desc}' has an invalid quantity or price.")
        if qty < 0 or price < 0:
            raise DueflowError(f"Line item '{desc}' cannot have a negative quantity or price.")
        out.append({"description": desc[:500], "quantity": qty, "unit_price": round(price, 2)})
    if not out:
        raise DueflowError("An invoice needs at least one line item with a description.")
    return out


def totals(inv: Invoice) -> dict:
    subtotal = round(sum(i["quantity"] * i["unit_price"] for i in (inv.items or [])), 2)
    discount = round(min(float(inv.discount or 0), subtotal), 2)
    taxable = subtotal - discount
    tax = round(taxable * float(inv.tax_rate or 0) / 100, 2)
    return {"subtotal": subtotal, "discount": discount, "taxable": taxable, "tax": tax,
            "total": round(taxable + tax, 2)}


# ---------- status ----------

def effective_status(inv: Invoice, today: date | None = None) -> str:
    if inv.status in ("paid", "void", "draft"):
        return inv.status
    today = today or date.today()
    if inv.due_date and inv.due_date < today.isoformat():
        return "overdue"
    return inv.status  # sent


def days_overdue(inv: Invoice) -> int:
    if effective_status(inv) != "overdue":
        return 0
    return (date.today() - date.fromisoformat(inv.due_date)).days


def _parse_date(value: str | None, field: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise DueflowError(f"{field} must be a date in YYYY-MM-DD format, got '{value}'.")


# ---------- links ----------

def public_url(inv: Invoice) -> str:
    return f"{BASE_URL}/i/{inv.public_id}"


def edit_url(inv: Invoice) -> str:
    return f"{BASE_URL}/invoices/{inv.id}"


def upi_link(inv: Invoice) -> str | None:
    user = inv.user
    if not user.upi_id or inv.currency != "INR":
        return None
    amount = totals(inv)["total"]
    return (f"upi://pay?pa={quote(user.upi_id)}&pn={quote(user.business_name or user.email)}"
            f"&am={amount:.2f}&cu=INR&tn={quote('Invoice ' + inv.number)}")


def whatsapp_link(inv: Invoice) -> str:
    t = totals(inv)
    msg = (f"Hi {inv.client_name}, here is invoice {inv.number} for "
           f"{fmt_money(t['total'], inv.currency)}, due {inv.due_date}. "
           f"View & pay: {public_url(inv)}")
    return "https://wa.me/?text=" + quote(msg)


# ---------- events ----------

def log(db: Session, inv: Invoice, actor: str, kind: str, detail: str = "") -> None:
    db.add(Event(invoice=inv, actor=actor, kind=kind, detail=detail))


# ---------- invoices ----------

def create_invoice(db: Session, user: User, *, client_name: str, items, actor: str = "you",
                   client_email: str = "", client_address: str = "", client_gstin: str = "",
                   tax_rate: float = 18.0, discount: float = 0.0, currency: str = "INR",
                   issue_date: str | None = None, due_date: str | None = None,
                   due_in_days: int = 15, notes: str = "") -> Invoice:
    client_name = (client_name or "").strip()
    if not client_name:
        raise DueflowError("client_name is required.")
    currency = (currency or "INR").upper()
    if currency not in CURRENCY_SYMBOLS:
        raise DueflowError(f"Unsupported currency {currency}. Use one of {', '.join(CURRENCY_SYMBOLS)}.")
    if not 0 <= float(tax_rate) <= 100:
        raise DueflowError("tax_rate must be between 0 and 100.")
    issue = _parse_date(issue_date, "issue_date") or date.today().isoformat()
    due = _parse_date(due_date, "due_date") or (
        date.fromisoformat(issue) + timedelta(days=int(due_in_days))).isoformat()
    if due < issue:
        raise DueflowError("due_date cannot be before issue_date.")

    number = f"INV-{user.next_invoice_seq:04d}"
    user.next_invoice_seq += 1
    inv = Invoice(
        user=user, number=number, client_name=client_name[:255], client_email=client_email or "",
        client_address=client_address or "", client_gstin=(client_gstin or "").upper(),
        items=clean_items(items), tax_rate=float(tax_rate), discount=max(float(discount or 0), 0),
        currency=currency, issue_date=issue, due_date=due, notes=notes or "",
        status="draft", created_via="claude" if actor == "claude" else "web",
    )
    db.add(inv)
    log(db, inv, actor, "created",
        f"Draft created for {client_name} · {fmt_money(totals(inv)['total'], currency)}")
    db.commit()
    db.refresh(inv)
    return inv


def find_invoice(db: Session, user: User, number_or_id) -> Invoice:
    key = str(number_or_id).strip().upper()
    if key.isdigit() and len(key) <= 4:
        key = f"INV-{int(key):04d}"
    stmt = select(Invoice).where(Invoice.user_id == user.id, Invoice.number == key)
    inv = db.scalars(stmt).first()
    if not inv:
        raise DueflowError(f"No invoice {number_or_id} found. Use list_invoices to see invoice numbers.")
    return inv


def update_invoice(db: Session, inv: Invoice, changes: dict, actor: str = "you") -> list[str]:
    changed = []
    for field in EDITABLE_FIELDS:
        if field not in changes or changes[field] is None:
            continue
        value = changes[field]
        if field in ("issue_date", "due_date"):
            value = _parse_date(value, field)
            if not value:
                continue
        elif field in ("tax_rate", "discount"):
            value = float(value)
            if value < 0 or (field == "tax_rate" and value > 100):
                raise DueflowError(f"Invalid {field}: {value}")
        elif field == "currency":
            value = str(value).upper()
            if value not in CURRENCY_SYMBOLS:
                raise DueflowError(f"Unsupported currency {value}.")
        elif field == "client_name":
            value = str(value).strip()
            if not value:
                raise DueflowError("client_name cannot be empty.")
        if getattr(inv, field) != value:
            setattr(inv, field, value)
            changed.append(field.replace("_", " "))
    if changes.get("items") is not None:
        new_items = clean_items(changes["items"])
        if new_items != inv.items:
            inv.items = new_items
            changed.append("line items")
    if inv.due_date and inv.issue_date and inv.due_date < inv.issue_date:
        raise DueflowError("due_date cannot be before issue_date.")
    if changed:
        inv.updated_at = now()
        log(db, inv, actor, "edited", "Changed " + ", ".join(changed))
    db.commit()
    return changed


def set_status(db: Session, inv: Invoice, status: str, actor: str = "you") -> None:
    status = status.lower().strip()
    if status not in ("draft", "sent", "paid", "void"):
        raise DueflowError("status must be one of: draft, sent, paid, void.")
    if inv.status == status:
        return
    inv.status = status
    inv.paid_at = now() if status == "paid" else None
    labels = {"sent": "Marked as sent to client", "paid": "Payment received 🎉",
              "draft": "Moved back to draft", "void": "Invoice voided"}
    log(db, inv, actor, status, labels[status])
    db.commit()


def record_view(db: Session, inv: Invoice) -> None:
    inv.view_count = (inv.view_count or 0) + 1
    first = inv.last_viewed_at is None
    inv.last_viewed_at = now()
    if first:
        log(db, inv, "client", "viewed", "Client opened the invoice for the first time")
    db.commit()


def invoice_dict(inv: Invoice, full: bool = False) -> dict:
    t = totals(inv)
    d = {
        "number": inv.number,
        "client_name": inv.client_name,
        "total": t["total"],
        "total_formatted": fmt_money(t["total"], inv.currency),
        "currency": inv.currency,
        "status": effective_status(inv),
        "issue_date": inv.issue_date,
        "due_date": inv.due_date,
        "days_overdue": days_overdue(inv),
        "client_has_viewed": bool(inv.view_count),
        "edit_url": edit_url(inv),
        "public_url": public_url(inv),
    }
    if full:
        d.update({
            "client_email": inv.client_email, "client_address": inv.client_address,
            "client_gstin": inv.client_gstin, "items": inv.items, "tax_rate": inv.tax_rate,
            "discount": inv.discount, "notes": inv.notes, **{k: t[k] for k in ("subtotal", "tax")},
            "view_count": inv.view_count,
            "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
            "whatsapp_share_link": whatsapp_link(inv),
            "activity": [{"at": e.at.isoformat(timespec="minutes"), "by": e.actor, "what": e.detail}
                         for e in inv.events[:15]],
        })
    return d


def list_invoices(db: Session, user: User, status: str = "all", client: str = "") -> list[Invoice]:
    stmt = select(Invoice).where(Invoice.user_id == user.id).order_by(Invoice.id.desc())
    invs = list(db.scalars(stmt))
    if status and status != "all":
        if status == "unpaid":
            invs = [i for i in invs if effective_status(i) in ("sent", "overdue")]
        else:
            invs = [i for i in invs if effective_status(i) == status]
    if client:
        invs = [i for i in invs if client.lower() in i.client_name.lower()]
    return invs


def summary(db: Session, user: User) -> dict:
    invs = list_invoices(db, user)
    month = date.today().strftime("%Y-%m")
    out = {"outstanding": 0.0, "overdue": 0.0, "paid_this_month": 0.0, "draft": 0.0,
           "count": len(invs), "overdue_count": 0, "unpaid_count": 0}
    debtors: dict[str, float] = {}
    for inv in invs:
        if inv.currency != "INR":
            continue  # headline numbers are in INR
        total = totals(inv)["total"]
        st = effective_status(inv)
        if st in ("sent", "overdue"):
            out["outstanding"] += total
            out["unpaid_count"] += 1
            debtors[inv.client_name] = debtors.get(inv.client_name, 0) + total
        if st == "overdue":
            out["overdue"] += total
            out["overdue_count"] += 1
        if st == "draft":
            out["draft"] += total
        if st == "paid" and inv.paid_at and inv.paid_at.strftime("%Y-%m") == month:
            out["paid_this_month"] += total
    out["top_debtors"] = sorted(debtors.items(), key=lambda kv: -kv[1])[:5]
    return out
