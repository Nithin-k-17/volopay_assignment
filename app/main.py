"""Dueflow web app: overview, invoices, clients, Claude connection, public invoice pages, and MCP."""
import io
import os
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path

import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from starlette.middleware.sessions import SessionMiddleware

from . import insights
from . import services as svc
from .db import Event, Invoice, SessionLocal, User, init_db, new_token, now
from .mcp_server import TokenRouter, build_mcp_asgi, mcp
from .seed import seed_demo

BASE_DIR = Path(__file__).parent
mcp_asgi = build_mcp_asgi()

TOOLS = [
    ("create_invoice", "Turns what you described into a draft invoice"),
    ("update_invoice", "Changes any field or line item"),
    ("list_invoices", "Finds unpaid, overdue or paid invoices, with totals"),
    ("get_invoice", "Shows full details, whether the client opened it, and its history"),
    ("set_invoice_status", "Marks an invoice as sent, paid, void or draft"),
    ("record_reminder", "Logs a reminder Claude wrote on the timeline"),
    ("get_insights", "Shows your money health, overdue amounts by age, and next actions"),
    ("list_clients", "Shows every client's reliability score and payment habits"),
    ("set_business_profile", "Saves your name, GSTIN, address and UPI ID"),
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    seed_demo()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Dueflow", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=os.environ.get("SECRET_KEY", "dev-secret-change-me"),
                   max_age=60 * 60 * 24 * 30, same_site="lax", https_only=svc.BASE_URL.startswith("https"))
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
app.mount("/mcp", TokenRouter(mcp_asgi))


# ---------------- template helpers ----------------

def ago(dt: datetime | None) -> str:
    if not dt:
        return "never"
    secs = int((now() - dt).total_seconds())
    if secs < 45:
        return "just now"
    if secs < 3600:
        return f"{secs // 60} min ago"
    if secs < 86400:
        return f"{secs // 3600} h ago"
    days = secs // 86400
    if days == 1:
        return "yesterday"
    if days < 30:
        return f"{days} days ago"
    return dt.strftime("%d %b %Y")


def nice_date(iso: str | None) -> str:
    if not iso:
        return "—"
    d = date.fromisoformat(iso)
    return d.strftime("%d %b") + ("" if d.year == date.today().year else d.strftime(" %Y"))


def initials(name: str) -> str:
    return "".join(w[0] for w in name.split()[:2]).upper() or "?"


def nav_overdue(user: User | None) -> int:
    if not user:
        return 0
    return sum(1 for i in user.invoices if svc.effective_status(i) == "overdue")


templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals.update(
    money=svc.fmt_money, totals=svc.totals, status_of=svc.effective_status, days_overdue=svc.days_overdue,
    base_url=svc.BASE_URL, ago=ago, nice_date=nice_date, initials=initials, claude_link=insights.claude_link)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db=Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    return db.get(User, uid) if uid else None


def require_user(user: User | None = Depends(current_user)) -> User:
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def own_invoice(db, user: User, invoice_id: int) -> Invoice:
    inv = db.get(Invoice, invoice_id)
    if not inv or inv.user_id != user.id:
        raise HTTPException(404, "Invoice not found")
    return inv


def render(request: Request, name: str, **ctx):
    ctx.setdefault("nav_overdue", nav_overdue(ctx.get("user")))
    return templates.TemplateResponse(request, name, ctx)


def _version(db, user: User) -> str:
    """Changes whenever an invoice, event or Claude call changes, so open pages refresh live."""
    last_inv = db.scalar(select(func.max(Invoice.updated_at)).where(Invoice.user_id == user.id))
    last_evt = db.scalar(select(func.max(Event.id)).join(Invoice).where(Invoice.user_id == user.id))
    n_inv = db.scalar(select(func.count(Invoice.id)).where(Invoice.user_id == user.id))
    return f"{last_inv}|{last_evt}|{n_inv}"


# ---------------- public pages ----------------

@app.get("/", response_class=HTMLResponse)
def landing(request: Request, user=Depends(current_user)):
    if user:
        return RedirectResponse("/overview", 303)
    return render(request, "landing.html", user=None)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "auth.html", mode="login", error=None, user=None)


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), db=Depends(get_db)):
    user = db.scalars(select(User).where(User.email == email.strip().lower())).first()
    if not user or not svc.verify_password(password, user.password_hash):
        return render(request, "auth.html", mode="login", error="Wrong email or password.", user=None)
    request.session["uid"] = user.id
    return RedirectResponse("/overview", 303)


@app.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request):
    return render(request, "auth.html", mode="signup", error=None, user=None)


@app.post("/signup")
def signup(request: Request, email: str = Form(...), password: str = Form(...),
           business_name: str = Form(""), db=Depends(get_db)):
    email = email.strip().lower()
    if "@" not in email or len(password) < 6:
        return render(request, "auth.html", mode="signup", user=None,
                      error="Enter a valid email and a password of at least 6 characters.")
    if db.scalars(select(User).where(User.email == email)).first():
        return render(request, "auth.html", mode="signup", user=None,
                      error="An account with this email already exists. Log in instead.")
    user = User(email=email, password_hash=svc.hash_password(password), business_name=business_name.strip())
    db.add(user)
    db.commit()
    request.session["uid"] = user.id
    return RedirectResponse("/settings?welcome=1", 303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", 303)


# ---------------- app pages ----------------

@app.get("/overview", response_class=HTMLResponse)
def overview(request: Request, user=Depends(require_user), db=Depends(get_db)):
    invs = svc.list_invoices(db, user)
    paid = [i for i in invs if i.status == "paid" and i.paid_at]
    avg = (round(sum((i.paid_at.date() - date.fromisoformat(i.issue_date)).days for i in paid) / len(paid))
           if paid else None)
    hour = datetime.now().hour
    return render(
        request, "overview.html", user=user, s=svc.summary(db, user), series=insights.monthly_series(invs),
        aging=insights.aging(invs), actions=insights.next_actions(invs, user), health=insights.health_score(invs),
        events=insights.recent_events(db, user), prompts=insights.CLAUDE_PROMPTS,
        by_claude=sum(1 for i in invs if i.created_via == "claude"),
        avg_days_label=f"Clients pay in {avg} days on average" if avg is not None else "No payments yet",
        greeting="Good morning" if hour < 12 else ("Good afternoon" if hour < 17 else "Good evening"),
        today_label=date.today().strftime("%d %b %Y"), month_label=date.today().strftime("%b"),
        version=_version(db, user))


@app.get("/dashboard")
def old_dashboard():
    return RedirectResponse("/overview", 303)


@app.get("/invoices", response_class=HTMLResponse)
def invoices_page(request: Request, status: str = "all", q: str = "", user=Depends(require_user), db=Depends(get_db)):
    every = svc.list_invoices(db, user, client=q)
    counts = {k: len(svc.list_invoices(db, user, status=k, client=q)) if k != "all" else len(every)
              for k in ("all", "draft", "unpaid", "overdue", "paid")}
    return render(request, "dashboard.html", user=user, invoices=svc.list_invoices(db, user, status=status, client=q),
                  s=svc.summary(db, user), status=status, q=q, counts=counts, version=_version(db, user))


@app.get("/clients", response_class=HTMLResponse)
def clients_page(request: Request, user=Depends(require_user), db=Depends(get_db)):
    return render(request, "clients.html", user=user, clients=insights.client_stats(svc.list_invoices(db, user)))


@app.get("/api/version")
def version(user=Depends(require_user), db=Depends(get_db)):
    """Polled by open pages. Also returns the newest activity so the page can announce it."""
    last = insights.recent_events(db, user, limit=1)
    e = last[0] if last else None
    who = {"claude": "✦ Claude", "client": "Your client", "you": "You"}
    return JSONResponse({"v": _version(db, user), "event": {
        "id": e.id, "actor": e.actor, "who": who.get(e.actor, "Someone"), "number": e.invoice.number,
        "client": e.invoice.client_name, "kind": e.kind, "invoice_id": e.invoice.id,
    } if e else None})


@app.get("/api/mcp-status")
def mcp_status(user=Depends(require_user)):
    return JSONResponse({"connected": user.last_mcp_at is not None, "calls": user.mcp_calls or 0})


@app.post("/invoices/new")
def new_invoice(user=Depends(require_user), db=Depends(get_db)):
    inv = svc.create_invoice(db, user, client_name="New client",
                             items=[{"description": "Service", "quantity": 1, "unit_price": 0}])
    return RedirectResponse(f"/invoices/{inv.id}", 303)


def _editor(request, db, user, inv, error=None, saved=0):
    return render(request, "invoice_edit.html", user=user, inv=inv, error=error, saved=saved,
                  public_url=svc.public_url(inv), wa=svc.whatsapp_link(inv),
                  reminders=insights.reminder_texts(inv), version=_version(db, user))


@app.get("/invoices/{invoice_id}", response_class=HTMLResponse)
def edit_invoice(request: Request, invoice_id: int, saved: int = 0, user=Depends(require_user), db=Depends(get_db)):
    return _editor(request, db, user, own_invoice(db, user, invoice_id), saved=saved)


@app.post("/invoices/{invoice_id}")
async def save_invoice(request: Request, invoice_id: int, user=Depends(require_user), db=Depends(get_db)):
    inv = own_invoice(db, user, invoice_id)
    form = await request.form()
    descs, qtys, prices = (form.getlist("item_description"), form.getlist("item_quantity"),
                           form.getlist("item_unit_price"))
    items = [{"description": d, "quantity": q or 0, "unit_price": p or 0}
             for d, q, p in zip(descs, qtys, prices) if str(d).strip()]
    changes = {f: form.get(f) for f in svc.EDITABLE_FIELDS if form.get(f) is not None}
    for f in ("tax_rate", "discount"):
        if changes.get(f) == "":
            changes[f] = 0
    changes["items"] = items
    try:
        svc.update_invoice(db, inv, changes, actor="you")
    except (svc.DueflowError, ValueError) as e:
        db.rollback()
        db.refresh(inv)
        return _editor(request, db, user, inv, error=str(e))
    return RedirectResponse(f"/invoices/{inv.id}?saved=1", 303)


@app.post("/invoices/{invoice_id}/status")
def change_status(invoice_id: int, status: str = Form(...), user=Depends(require_user), db=Depends(get_db)):
    inv = own_invoice(db, user, invoice_id)
    svc.set_status(db, inv, status, actor="you")
    return RedirectResponse(f"/invoices/{inv.id}", 303)


@app.post("/invoices/{invoice_id}/reminder")
def log_reminder(invoice_id: int, channel: str = Form("other"), message: str = Form(""),
                 user=Depends(require_user), db=Depends(get_db)):
    inv = own_invoice(db, user, invoice_id)
    via = {"whatsapp": "WhatsApp", "email": "email"}.get(channel, "copied text")
    svc.log(db, inv, "you", "reminder", f"Reminder via {via}: {message[:600]}")
    db.commit()
    return JSONResponse({"ok": True})


@app.post("/invoices/{invoice_id}/delete")
def delete_invoice(invoice_id: int, user=Depends(require_user), db=Depends(get_db)):
    inv = own_invoice(db, user, invoice_id)
    db.delete(inv)
    db.commit()
    return RedirectResponse("/invoices", 303)


@app.get("/connect", response_class=HTMLResponse)
def connect_page(request: Request, saved: int = 0, user=Depends(require_user)):
    return render(request, "connect.html", user=user, saved=saved, tools=TOOLS, prompts=insights.CLAUDE_PROMPTS,
                  mcp_url=f"{svc.BASE_URL}/mcp/{user.mcp_token}")


@app.post("/connect/rotate")
def rotate_token(user=Depends(require_user), db=Depends(get_db)):
    user.mcp_token = new_token(18)
    user.last_mcp_at = None
    db.commit()
    return RedirectResponse("/connect?saved=1", 303)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, welcome: int = 0, saved: int = 0, user=Depends(require_user)):
    return render(request, "settings.html", user=user, welcome=welcome, saved=saved)


@app.post("/settings")
def save_settings(business_name: str = Form(""), business_address: str = Form(""), gstin: str = Form(""),
                  upi_id: str = Form(""), phone: str = Form(""), user=Depends(require_user), db=Depends(get_db)):
    user.business_name, user.business_address = business_name.strip(), business_address.strip()
    user.gstin, user.upi_id, user.phone = gstin.strip().upper(), upi_id.strip(), phone.strip()
    db.commit()
    return RedirectResponse("/settings?saved=1", 303)


# ---------------- client-facing invoice ----------------

@app.get("/i/{public_id}", response_class=HTMLResponse)
def public_invoice(request: Request, public_id: str, user=Depends(current_user), db=Depends(get_db)):
    inv = db.scalars(select(Invoice).where(Invoice.public_id == public_id)).first()
    is_owner = bool(user and inv and inv.user_id == user.id)
    if not is_owner:
        if not inv or inv.status == "draft":
            raise HTTPException(404, "This invoice does not exist or has not been sent yet.")
        svc.record_view(db, inv)
    return render(request, "invoice_public.html", inv=inv, user=user, is_owner=is_owner,
                  upi=svc.upi_link(inv), nav_overdue=0)


@app.get("/i/{public_id}/qr.svg")
def public_qr(public_id: str, db=Depends(get_db)):
    inv = db.scalars(select(Invoice).where(Invoice.public_id == public_id)).first()
    link = svc.upi_link(inv) if inv else None
    if not link:
        raise HTTPException(404)
    img = qrcode.make(link, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code == 303:
        return RedirectResponse(exc.headers["Location"], 303)
    return templates.TemplateResponse(request, "error.html", {"code": exc.status_code, "detail": exc.detail,
                                                             "user": None}, status_code=exc.status_code)
