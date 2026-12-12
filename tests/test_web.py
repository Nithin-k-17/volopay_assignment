from sqlalchemy import select

from app.db import Invoice, SessionLocal


def test_public_pages(client):
    for path in ("/", "/login", "/signup", "/healthz"):
        assert client.get(path).status_code == 200


def test_app_pages_need_login(client):
    for path in ("/overview", "/invoices", "/clients", "/connect", "/settings"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_demo_pages_render(demo):
    for path in ("/overview", "/invoices", "/invoices?status=overdue", "/clients", "/connect",
                 "/settings", "/invoices/1", "/api/version"):
        assert demo.get(path).status_code == 200, path


def test_edit_invoice_from_the_app(demo):
    url = demo.post("/invoices/new", follow_redirects=False).headers["location"]
    r = demo.post(url, data={"client_name": "Test Co", "item_description": ["Audit", "Report"],
                             "item_quantity": ["2", "1"], "item_unit_price": ["1000", "500"],
                             "tax_rate": "18", "discount": "0", "currency": "INR"}, follow_redirects=False)
    assert r.status_code == 303
    page = demo.get(url).text
    assert "Test Co" in page and "Changed" in page


def test_drafts_are_private_and_sent_invoices_are_public(client):
    with SessionLocal() as db:
        draft = db.scalars(select(Invoice).where(Invoice.status == "draft")).first()
        sent = db.scalars(select(Invoice).where(Invoice.status == "sent")).first()
    client.get("/logout")
    assert client.get(f"/i/{draft.public_id}").status_code == 404
    r = client.get(f"/i/{sent.public_id}")
    assert r.status_code == 200 and sent.number in r.text
    assert client.get(f"/i/{sent.public_id}/qr.svg").headers["content-type"].startswith("image/svg")


def test_users_cannot_open_other_users_invoices(client):
    client.post("/signup", data={"email": "other@test.dev", "password": "secret123", "business_name": "Other"})
    assert client.get("/invoices/1").status_code == 404
    client.get("/logout")
