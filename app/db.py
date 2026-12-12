"""Database models. SQLite locally, Postgres in production (set DATABASE_URL)."""
import os
import secrets
from datetime import datetime, timezone

from sqlalchemy import (
    JSON, Column, DateTime, Float, ForeignKey, Integer, String, Text, create_engine,
)
from sqlalchemy.orm import DeclarativeBase, relationship, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./dueflow.db")
if DATABASE_URL.startswith("postgres://"):  # Render/Heroku style URLs
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_token(n: int = 24) -> str:
    return secrets.token_urlsafe(n)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    business_name = Column(String(255), default="")
    business_address = Column(Text, default="")
    gstin = Column(String(32), default="")
    upi_id = Column(String(128), default="")
    phone = Column(String(32), default="")
    mcp_token = Column(String(64), unique=True, index=True, default=lambda: new_token(18))
    next_invoice_seq = Column(Integer, default=1)
    last_mcp_at = Column(DateTime, nullable=True)  # last time the user's Claude called Dueflow
    mcp_calls = Column(Integer, default=0)
    created_at = Column(DateTime, default=now)

    invoices = relationship("Invoice", back_populates="user", cascade="all, delete-orphan")


class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    number = Column(String(32), nullable=False)
    public_id = Column(String(64), unique=True, index=True, default=lambda: new_token(9))

    client_name = Column(String(255), nullable=False)
    client_email = Column(String(255), default="")
    client_address = Column(Text, default="")
    client_gstin = Column(String(32), default="")

    items = Column(JSON, default=list)  # [{description, quantity, unit_price}]
    tax_rate = Column(Float, default=18.0)
    discount = Column(Float, default=0.0)
    currency = Column(String(8), default="INR")

    issue_date = Column(String(10))  # YYYY-MM-DD
    due_date = Column(String(10))
    notes = Column(Text, default="")
    status = Column(String(16), default="draft")  # draft | sent | paid | void
    paid_at = Column(DateTime, nullable=True)

    view_count = Column(Integer, default=0)
    last_viewed_at = Column(DateTime, nullable=True)
    created_via = Column(String(16), default="web")  # claude | web
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    user = relationship("User", back_populates="invoices")
    events = relationship(
        "Event", back_populates="invoice", cascade="all, delete-orphan", order_by="Event.at.desc()"
    )


class Event(Base):
    """Activity timeline: who did what to an invoice (Claude, the owner, or the client)."""
    __tablename__ = "events"
    id = Column(Integer, primary_key=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False, index=True)
    actor = Column(String(16), default="you")  # claude | you | client
    kind = Column(String(32), nullable=False)
    detail = Column(Text, default="")
    at = Column(DateTime, default=now)

    invoice = relationship("Invoice", back_populates="events")


def init_db() -> None:
    Base.metadata.create_all(engine)
