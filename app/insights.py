"""Smart features built from plain rules and arithmetic. No AI, no model, no API keys.

The "thinking" (writing invoices from messy notes, writing reminders in your voice) is done by the
customer's own Claude through MCP. This module only turns stored numbers into useful signals.
"""
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services as svc
from .db import Event, Invoice, User


def _month_keys(n: int = 6) -> list[str]:
    d = date.today().replace(day=1)
    keys = []
    for _ in range(n):
        keys.append(d.strftime("%Y-%m"))
        d = (d - timedelta(days=1)).replace(day=1)
    return list(reversed(keys))


def monthly_series(invs: list[Invoice], months: int = 6) -> list[dict]:
    """Invoiced (by issue month) vs collected (by paid month), INR only."""
    keys = _month_keys(months)
    billed, paid = defaultdict(float), defaultdict(float)
    for inv in invs:
        if inv.currency != "INR" or inv.status in ("void", "draft"):
            continue
        total = svc.totals(inv)["total"]
        billed[inv.issue_date[:7]] += total
        if inv.status == "paid" and inv.paid_at:
            paid[inv.paid_at.strftime("%Y-%m")] += total
    top = max([billed[k] for k in keys] + [paid[k] for k in keys] + [1])
    out = []
    for k in keys:
        label = date.fromisoformat(k + "-01").strftime("%b")
        out.append({"key": k, "label": label, "billed": billed[k], "paid": paid[k],
                    "billed_pct": round(billed[k] / top * 100, 1), "paid_pct": round(paid[k] / top * 100, 1)})
    return out


def aging(invs: list[Invoice]) -> list[dict]:
    """Unpaid money bucketed by how late it is."""
    buckets = [("Not due yet", None, -1), ("1–15 days late", 1, 15), ("16–30 days late", 16, 30),
               ("30+ days late", 31, 10**6)]
    sums = [0.0] * len(buckets)
    counts = [0] * len(buckets)
    for inv in invs:
        st = svc.effective_status(inv)
        if inv.currency != "INR" or st not in ("sent", "overdue"):
            continue
        late = svc.days_overdue(inv)
        idx = 0 if late <= 0 else next(i for i, (_, lo, hi) in enumerate(buckets) if lo and lo <= late <= hi)
        sums[idx] += svc.totals(inv)["total"]
        counts[idx] += 1
    total = sum(sums) or 1
    tones = ["blue", "amber", "orange", "red"]
    return [{"label": b[0], "amount": s, "count": c, "pct": round(s / total * 100, 1), "tone": t}
            for b, s, c, t in zip(buckets, sums, counts, tones)]


def client_stats(invs: list[Invoice]) -> list[dict]:
    """Per-client totals plus a 0–100 reliability score from real payment behaviour."""
    by = defaultdict(list)
    for inv in invs:
        if inv.status != "void":
            by[inv.client_name].append(inv)
    out = []
    for name, lst in by.items():
        paid = [i for i in lst if i.status == "paid" and i.paid_at]
        days_to_pay = [max((i.paid_at.date() - date.fromisoformat(i.issue_date)).days, 0) for i in paid]
        late_paid = [i for i in paid if i.paid_at.date().isoformat() > i.due_date]
        overdue = [i for i in lst if svc.effective_status(i) == "overdue"]
        unpaid = sum(svc.totals(i)["total"] for i in lst if svc.effective_status(i) in ("sent", "overdue"))
        billed = sum(svc.totals(i)["total"] for i in lst if i.status != "draft")
        score = 100
        score -= 15 * len(late_paid)
        score -= sum(min(svc.days_overdue(i), 60) for i in overdue) * 0.8
        if not paid:
            score = min(score, 70)  # no payment history yet
        score = int(max(5, min(100, score)))
        grade = "Reliable" if score >= 80 else ("Watch" if score >= 50 else "Risky")
        out.append({
            "name": name, "email": next((i.client_email for i in lst if i.client_email), ""),
            "invoices": len(lst), "billed": billed, "unpaid": unpaid, "paid_count": len(paid),
            "avg_days": round(sum(days_to_pay) / len(days_to_pay)) if days_to_pay else None,
            "overdue": len(overdue), "score": score, "grade": grade,
            "initials": "".join(w[0] for w in name.split()[:2]).upper(),
        })
    return sorted(out, key=lambda c: -c["billed"])


def next_actions(invs: list[Invoice], user: User) -> list[dict]:
    """Rule-based 'what should I do now' list, most urgent first."""
    acts = []
    today = date.today()
    for inv in invs:
        st = svc.effective_status(inv)
        amt = svc.fmt_money(svc.totals(inv)["total"], inv.currency)
        if st == "overdue":
            d = svc.days_overdue(inv)
            acts.append({"prio": 100 + d, "tone": "red", "icon": "alert",
                         "title": f"{inv.client_name} is {d} days late on {amt}",
                         "hint": f"{inv.number} · send a {'firm' if d > 14 else 'friendly'} reminder",
                         "href": f"/invoices/{inv.id}#remind", "cta": "Remind"})
        elif st == "sent" and inv.view_count and inv.due_date <= (today + timedelta(days=3)).isoformat():
            acts.append({"prio": 60, "tone": "amber", "icon": "eye",
                         "title": f"{inv.client_name} opened {inv.number} but hasn't paid",
                         "hint": f"Due {inv.due_date} · a gentle nudge works best now",
                         "href": f"/invoices/{inv.id}#remind", "cta": "Nudge"})
        elif st == "sent" and not inv.view_count and inv.issue_date <= (today - timedelta(days=2)).isoformat():
            acts.append({"prio": 50, "tone": "amber", "icon": "eye-off",
                         "title": f"{inv.client_name} hasn't opened {inv.number} yet",
                         "hint": "Re-share the link on WhatsApp, where it's more likely to be seen",
                         "href": f"/invoices/{inv.id}", "cta": "Re-share"})
        elif st == "draft":
            acts.append({"prio": 40, "tone": "blue", "icon": "send",
                         "title": f"Draft {inv.number} for {inv.client_name} ({amt}) is waiting",
                         "hint": "Review it and mark as sent to start the due-date clock",
                         "href": f"/invoices/{inv.id}", "cta": "Review"})
    if not user.upi_id:
        acts.append({"prio": 30, "tone": "blue", "icon": "qr", "title": "Add your UPI ID",
                     "hint": "Invoices with a scan-to-pay QR code tend to get paid faster",
                     "href": "/settings", "cta": "Add"})
    if user.last_mcp_at is None:
        acts.append({"prio": 35, "tone": "violet", "icon": "spark", "title": "Connect your Claude",
                     "hint": "Create invoices just by describing your work in Claude",
                     "href": "/connect", "cta": "Connect"})
    return sorted(acts, key=lambda a: -a["prio"])[:6]


def health_score(invs: list[Invoice]) -> int:
    """Share of billed money that is paid or not yet late, from 0 to 100."""
    good = bad = 0.0
    for inv in invs:
        if inv.currency != "INR" or inv.status in ("draft", "void"):
            continue
        t = svc.totals(inv)["total"]
        if svc.effective_status(inv) == "overdue":
            bad += t
        else:
            good += t
    return round(good / (good + bad) * 100) if (good + bad) else 100


def recent_events(db: Session, user: User, limit: int = 8) -> list[Event]:
    stmt = (select(Event).join(Invoice).where(Invoice.user_id == user.id)
            .order_by(Event.at.desc(), Event.id.desc()).limit(limit))
    return list(db.scalars(stmt))


# ---------- reminder templates (string templates, filled with invoice data) ----------

def reminder_texts(inv: Invoice) -> dict[str, str]:
    u = inv.user
    me = u.business_name or "me"
    amt = svc.fmt_money(svc.totals(inv)["total"], inv.currency)
    link = svc.public_url(inv)
    late = svc.days_overdue(inv)
    due_nice = date.fromisoformat(inv.due_date).strftime("%d %b")
    due_txt = f"was due on {due_nice}" if late else f"is due on {due_nice}"
    upi = f" You can pay instantly by UPI from the link." if svc.upi_link(inv) else ""
    first = inv.client_name.split()[0]
    return {
        "friendly": (f"Hi {first}, hope you're doing well! Just a gentle reminder that invoice {inv.number} "
                     f"for {amt} {due_txt}. Here's the link: {link}.{upi} Thanks so much! – {me}"),
        "firm": (f"Hi {first}, invoice {inv.number} for {amt} {due_txt}"
                 f"{f' and is now {late} days overdue' if late else ''}. Could you please arrange payment "
                 f"this week? Invoice and payment details: {link}.{upi} Thank you, {me}"),
        "final": (f"Hi {first}, this is a final reminder that {amt} for invoice {inv.number} remains unpaid "
                  f"{f'({late} days past due)' if late else ''}. Please clear it within 3 days or let me know "
                  f"if there is an issue I can help resolve. {link} – {me}"),
    }


def wa_link(text: str) -> str:
    return "https://wa.me/?text=" + quote(text)


# ---------- "Ask Claude" deep links (opens the user's own Claude with a ready prompt) ----------

def claude_link(prompt: str) -> str:
    return "https://claude.ai/new?q=" + quote(prompt)


CLAUDE_PROMPTS = [
    ("Invoice from notes", "Using Dueflow, create an invoice for <client>: <what you did, hours, rates>. 18% GST, due in 15 days."),
    ("Who owes me?", "Using Dueflow, who owes me money right now? Sort by how late they are."),
    ("Chase late payers", "Using Dueflow, write a short polite WhatsApp reminder for each overdue invoice and log each one with record_reminder."),
    ("Monthly summary", "Using Dueflow, summarise this month: invoiced, collected, still pending, and which clients pay slowest."),
    ("Timesheet → invoice", "Here's my timesheet. Using Dueflow, turn it into one invoice per client:\n<paste timesheet>"),
]
