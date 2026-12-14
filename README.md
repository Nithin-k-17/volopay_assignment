# Dueflow: invoices your Claude writes, Dueflow collects

**Live app: [https://dueflow-fnnt.onrender.com](https://dueflow-fnnt.onrender.com)**

**Dueflow** is invoicing and payment collection for freelancers and small agencies in India.
The customer's own Claude does the thinking: it turns a chat, a timesheet or an email into line items,
GST and due dates, and writes the payment reminders. Dueflow does everything else. It stores the invoice,
lets you edit it, numbers it, does the GST math, hosts a live invoice page with a UPI scan-to-pay QR,
tracks when the client opens it, flags overdue invoices and keeps a full activity timeline.

**No AI inside.** There are no OpenAI, Anthropic or other AI keys anywhere in this codebase. Dueflow is
plain Python (FastAPI + SQLAlchemy) plus an MCP server that Claude connects to.

```
You → Claude: "Bill Orbit 24 hrs of UI design at ₹2,000 + ₹8k handoff, 18% GST, due in 15 days"
Claude (thinking, paid by your Claude plan) → MCP → Dueflow: create_invoice(...)
Dueflow: saves draft INV-0007 → you edit it → "Mark as sent" → client opens the link, scans the UPI QR, pays
Later → Claude: "Who owes me money? Write a polite WhatsApp reminder" → list_invoices + record_reminder
```

## Live demo

| Item | Value |
|---|---|
| Live app | [https://dueflow-fnnt.onrender.com](https://dueflow-fnnt.onrender.com) |
| Test login | `demo@dueflow.app` / `dueflow-demo` |
| MCP link (demo account) | `https://dueflow-fnnt.onrender.com/mcp/demo-volopay` |

### Connect Dueflow to Claude (about 1 minute)
1. Open **claude.ai → Settings → Connectors → Add custom connector**.
2. Name: `Dueflow`. URL: `https://dueflow-fnnt.onrender.com/mcp/demo-volopay` (every account has its own
   private URL under **Settings & Claude** in the app). Click **Add**. No sign-in is needed.
3. In a new chat, turn on **Dueflow** from the tools menu and ask:
   > Create an invoice for Acme Corp: 12 hours of UI design at ₹2,500/hour and a ₹5,000 logo. 18% GST, due in 10 days.
4. Open the app. The invoice appears on the Invoices page within about 3 seconds (it refreshes live).
   Edit anything, then click **Mark as sent** and open the client link.

Other prompts to try: *"Who owes me money?"*, *"Mark INV-0002 as paid"*,
*"Write a WhatsApp reminder for my overdue invoices and log it"*, *"Change INV-0003's due date to the 31st"*,
*"Here's my timesheet [paste]. Invoice Orbit for last week."*

## MCP tools

| Tool | What it does |
|---|---|
| `create_invoice` | Creates a draft invoice from line items Claude worked out. Returns the edit link and the client link |
| `update_invoice` | Changes any field or line items (paid invoices are locked) |
| `list_invoices` | Filters by draft / sent / unpaid / overdue / paid / client, and returns outstanding totals |
| `get_invoice` | Full invoice plus whether the client opened it, plus the activity history |
| `set_invoice_status` | Marks as draft, sent, paid or void |
| `record_reminder` | Logs a reminder Claude wrote on the invoice timeline |
| `get_insights` | Collection health, unpaid money by age, 6-month cash flow, prioritised next actions |
| `list_clients` | Clients with a reliability score, average days to pay and unpaid amounts |
| `set_business_profile` | Your name, GSTIN, address and UPI ID for the "From" block and the QR code |

It also ships 3 **MCP prompts** that appear in Claude's prompt menu: *Invoice from my notes*, *Chase late payments*,
and *Weekly money check-in*.

Errors come back as plain sentences (for example "No invoice INV-9999 found. Use list_invoices…"),
so Claude can fix its own mistakes.

## What a person can do in the app
- **Overview (home)**: a glossy receivables card with a collection-health ring, *Next best actions* (who to chase, which drafts to send),
  a 6-month invoiced-vs-collected chart, an unpaid-by-age breakdown, a live activity feed, and one-click **Ask your Claude** prompts.
- **Invoices**: filter tabs with counts, client avatars, "✦ Claude" tags, overdue days and view counts. Refreshes live when Claude adds something.
- **Invoice editor**: a Draft → Sent → Viewed → Paid stepper, inline line items with live totals, GST presets, and a glossy total card with status
  actions. A **payment reminder composer** offers Friendly, Firm or Final tones, then sends on WhatsApp or copies the text, and logs it on the timeline. There is also a full activity timeline.
- **Clients**: a reliability score (0–100) per client, based on their real payment history (late payments, days overdue), plus average days to pay and unpaid totals.
- **Client invoice page** (`/i/<id>`): a checkout-style page with the invoice card, order summary, CGST/SGST split, UPI QR + "Pay ₹X" button, PDF and a PAID stamp.
  Drafts are never visible to clients, and the owner's own visits aren't counted.
- **Connect Claude**: the private MCP URL, 3-step setup, ready-made prompts (copy or open in Claude), the tool list, and a **live connection light**
  that turns green when your Claude makes its first call.
- **Settings**: business profile with a live invoice preview and GSTIN format check.

### "Smart" without AI
Dueflow runs no AI of its own, by design, so its running cost stays at pure hosting. Every smart feature is plain rules and arithmetic (`app/insights.py`):
next-best-action rules, client reliability scores, aging buckets, collection health and reminder templates.
The real thinking (writing invoices from messy notes, writing a personal reminder) is done by the customer's own Claude through MCP.
The **"✦ Ask Claude"** buttons simply open `claude.ai/new?q=…` with a ready prompt.

## Run locally
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\uvicorn app.main:app --reload
```
Open http://localhost:8000. The MCP endpoint is `http://localhost:8000/mcp/demo-volopay`.
Tests (19 of them, covering GST maths, overdue logic, auth, privacy and every MCP tool, run the way Claude calls them):
```powershell
.\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
```
`python tests/mcp_smoke.py <url>` checks a running or deployed server over real HTTP.

## Deploy (free, about 5 minutes) on Render
1. Push this folder to a GitHub repo.
2. On render.com, go to **New → Blueprint**, pick the repo, and click **Apply**. `render.yaml` creates the web
   service (Docker) and a free Postgres database, and generates `SECRET_KEY`.
3. When it's live, open `https://<app>.onrender.com`. Links use Render's URL automatically. Set `BASE_URL`
   if you use a custom domain.

Note: on the free plan the app sleeps after 15 minutes without traffic, and the first request takes about
30–50 seconds. **Open the app in a browser right before recording or before reviewers test it.**
Without a `DATABASE_URL`, the app uses SQLite (fine locally, but the data resets on redeploy).

## Environment variables
| Var | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./dueflow.db` | Postgres in production |
| `SECRET_KEY` | dev value | Signs login cookies |
| `BASE_URL` | `RENDER_EXTERNAL_URL` or localhost | Used to build links in the app and in MCP responses |
| `DEMO_PASSWORD` / `DEMO_MCP_TOKEN` | `dueflow-demo` / `demo-volopay` | Seeded demo account |

## Project layout
```
app/
  main.py         web routes, auth, public invoice + QR, mounts MCP at /mcp/<token>
  mcp_server.py   the 9 MCP tools, 3 prompts + per-user token routing
  services.py     invoice logic: numbering, GST math, status/overdue, INR formatting, UPI links
  insights.py     rule-based smart features: next actions, client scores, aging, charts, reminder templates
  db.py           SQLAlchemy models: User, Invoice, Event (activity timeline)
  seed.py         demo account + sample invoices
  templates/      Jinja pages      static/style.css
tests/mcp_smoke.py  end-to-end MCP test (create → update → send → list → remind → errors)
```

## Design decisions
- **Claude writes, Dueflow keeps.** Everything Claude creates starts as a **draft**. A human reviews it and sends it. Money documents need a human in the loop.
- **Stateless MCP over HTTP with JSON responses.** It works behind any proxy or free host, and needs no sticky sessions.
- **One secret URL per account** instead of OAuth. That is simple enough for a 24-hour v1, and the URL can be regenerated. OAuth is the v2 plan.
- **The UPI QR is generated by the server** from a standard `upi://pay` link, so there are no payment-gateway fees in v1.
- The demo account's UPI ID is a placeholder, so scanning its QR won't send real money.
