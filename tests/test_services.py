from datetime import date, timedelta

import pytest

from app import services as svc
from app.db import Invoice


def make(items, tax=18.0, discount=0.0, status="sent", due_days=10):
    return Invoice(number="INV-0001", client_name="Acme", items=items, tax_rate=tax, discount=discount,
                   currency="INR", status=status, issue_date=date.today().isoformat(),
                   due_date=(date.today() + timedelta(days=due_days)).isoformat())


def test_indian_number_grouping():
    assert svc.fmt_money(1234567) == "₹12,34,567"
    assert svc.fmt_money(999) == "₹999"
    assert svc.fmt_money(100000.5) == "₹1,00,000.50"
    assert svc.fmt_money(2500, "USD") == "$2,500"


def test_totals_with_discount_and_gst():
    inv = make([{"description": "Design", "quantity": 12, "unit_price": 2500},
                {"description": "Logo", "quantity": 1, "unit_price": 5000}], discount=1000)
    t = svc.totals(inv)
    assert t["subtotal"] == 35000
    assert t["tax"] == 6120  # 18% of 34,000
    assert t["total"] == 40120


def test_discount_never_exceeds_subtotal():
    inv = make([{"description": "x", "quantity": 1, "unit_price": 100}], discount=500)
    assert svc.totals(inv)["total"] == 0


def test_overdue_is_computed_from_due_date():
    assert svc.effective_status(make([], due_days=-3)) == "overdue"
    assert svc.days_overdue(make([], due_days=-3)) == 3
    assert svc.effective_status(make([], due_days=5)) == "sent"
    assert svc.effective_status(make([], due_days=-3, status="paid")) == "paid"
    assert svc.effective_status(make([], due_days=-3, status="draft")) == "draft"


def test_line_item_validation():
    with pytest.raises(svc.DueflowError):
        svc.clean_items([])
    with pytest.raises(svc.DueflowError):
        svc.clean_items([{"description": "x", "quantity": -1, "unit_price": 10}])
    assert svc.clean_items([{"description": " a ", "quantity": "2", "unit_price": "10"}]) == [
        {"description": "a", "quantity": 2.0, "unit_price": 10.0}]


def test_password_hashing():
    h = svc.hash_password("secret123")
    assert svc.verify_password("secret123", h)
    assert not svc.verify_password("wrong", h)
