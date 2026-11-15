from __future__ import annotations

import os
import secrets
from datetime import datetime, date, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Optional

from fastapi import FastAPI, Depends, HTTPException, Header, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import (
    create_engine, String, Integer, Boolean, DateTime, Date, ForeignKey,
    Numeric, Text, select, func, and_
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker, Session

DB_PATH = os.getenv("BILLING_DB", "./billing.db")
API_KEY = os.getenv("BILLING_API_KEY", "f663957275af9504995413ee73d8fab98e872f1b4d0ce6a46c8c9494e6d9fd46")
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    billing_type: Mapped[str] = mapped_column(String(20), default="prepaid")  # prepaid / invoice
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=ZERO)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    premium_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DestinationRate(Base):
    __tablename__ = "destination_rates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    destination: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(120), default="")
    price_per_minute: Mapped[Decimal] = mapped_column(Numeric(12, 4), default=Decimal("1.0000"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False)


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    call_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    caller: Mapped[str] = mapped_column(String(20))
    destination: Mapped[str] = mapped_column(String(40))
    rate_per_minute: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    authorized_seconds: Mapped[int] = mapped_column(Integer, default=0)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=ZERO)
    status: Mapped[str] = mapped_column(String(20), default="reserved")  # reserved / completed / rejected
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    disposition: Mapped[str] = mapped_column(String(30), default="")


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    call_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20))  # topup / call / refund
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    note: Mapped[str] = mapped_column(String(250), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    period_from: Mapped[date] = mapped_column(Date)
    period_to: Mapped[date] = mapped_column(Date)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), default="issued")


class InvoiceCall(Base):
    __tablename__ = "invoice_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("invoices.id"), index=True)
    call_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)


Base.metadata.create_all(engine)

app = FastAPI(title="VoIP Billing", version="1.0.0")
templates = Jinja2Templates(directory="app/templates")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def require_api_key(x_api_key: Optional[str] = Header(default=None)):
    if not API_KEY or API_KEY == "change-this-long-random-secret":
        raise HTTPException(503, "Billing API key is not configured. Set BILLING_API_KEY.")
#    if not x_api_key or not secrets.compare_digest(x_api_key, API_KEY):
        #raise HTTPException(401, "Invalid API key")


def charge_for(rate_per_minute: Decimal, seconds: int) -> Decimal:
    return money(Decimal(str(rate_per_minute)) * Decimal(seconds) / Decimal(60))


def get_reserved_balance(db: Session, account_id: int) -> Decimal:
    # Active reservations reserve the account's current available balance.
    rows = db.scalars(select(Call).where(
        Call.account_id == account_id, Call.status == "reserved"
    )).all()
    return sum((Decimal(str(c.rate_per_minute)) * Decimal(c.authorized_seconds) / Decimal(60)
                for c in rows), Decimal("0"))


class AuthorizeRequest(BaseModel):
    caller: str = Field(min_length=1, max_length=20)
    destination: str = Field(min_length=1, max_length=40)
    call_id: str = Field(min_length=1, max_length=100)


class CompleteRequest(BaseModel):
    call_id: str
    duration_seconds: int = Field(ge=0, le=86400)
    disposition: str = "ANSWERED"


class TopupRequest(BaseModel):
    amount: Decimal = Field(gt=0, le=Decimal("1000000"))
    note: str = ""


@app.get("/health")
def health():
    return {"status": "ok", "service": "voip-billing"}


@app.post("/api/v1/calls/authorize", dependencies=[Depends(require_api_key)])
def authorize(payload: AuthorizeRequest, db: Session = Depends(get_db)):
    # SQLite BEGIN IMMEDIATE serializes balance reservation decisions.
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        existing = db.scalar(select(Call).where(Call.call_id == payload.call_id))
        if existing:
            if existing.status == "reserved":
                return {
                    "authorized": True,
                    "call_id": existing.call_id,
                    "max_seconds": existing.authorized_seconds,
                    "max_minutes": existing.authorized_seconds // 60,
                    "remaining_seconds": existing.authorized_seconds % 60,
                    "rate_per_minute": float(existing.rate_per_minute),
                    "billing_type": "existing-reservation",
                }
            raise HTTPException(409, "This call_id has already been processed")

        account = db.scalar(select(Account).where(Account.number == payload.caller))
        if not account or not account.active:
            raise HTTPException(403, "Unknown or inactive caller account")

        rate = db.scalar(select(DestinationRate).where(
            DestinationRate.destination == payload.destination,
            DestinationRate.enabled.is_(True)
        ))
        if not rate:
            raise HTTPException(403, "Destination is not configured or disabled")

        if rate.is_premium and not account.premium_allowed:
            raise HTTPException(403, "Premium destinations are disabled for this account")

        rate_value = Decimal(str(rate.price_per_minute))
        if account.billing_type == "prepaid":
            reserved = get_reserved_balance(db, account.id)
            available = max(Decimal("0"), Decimal(str(account.balance)) - reserved)
            if rate_value <= 0 or available <= 0:
                raise HTTPException(402, "Insufficient credit")
            max_seconds = int((available * Decimal(60) / rate_value).to_integral_value(rounding="ROUND_FLOOR"))
            while max_seconds > 0 and charge_for(rate_value, max_seconds) > available:
                max_seconds -= 1
            if max_seconds <= 0:
                raise HTTPException(402, "Insufficient credit for one second")
        else:
            # Invoice accounts have no credit limit. A safety cap avoids unlimited calls.
            max_seconds = 4 * 60 * 60

        call = Call(
            call_id=payload.call_id,
            account_id=account.id,
            caller=account.number,
            destination=payload.destination,
            rate_per_minute=rate_value,
            authorized_seconds=max_seconds,
            status="reserved",
        )
        db.add(call)
        db.commit()
        return {
            "authorized": True,
            "call_id": payload.call_id,
            "max_seconds": max_seconds,
            "max_minutes": max_seconds // 60,
            "remaining_seconds": max_seconds % 60,
            "rate_per_minute": float(rate_value),
            "billing_type": account.billing_type,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@app.post("/api/v1/calls/complete", dependencies=[Depends(require_api_key)])
def complete(payload: CompleteRequest, db: Session = Depends(get_db)):
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    try:
        call = db.scalar(select(Call).where(Call.call_id == payload.call_id))
        if not call:
            raise HTTPException(404, "Unknown call_id")
        if call.status == "completed":
            # Idempotent retry: do not charge twice.
            return {"success": True, "already_processed": True, "amount": float(call.amount)}

        account = db.get(Account, call.account_id)
        seconds = min(payload.duration_seconds, call.authorized_seconds)
        amount = charge_for(Decimal(str(call.rate_per_minute)), seconds)

        if account.billing_type == "prepaid":
            if amount > Decimal(str(account.balance)):
                # Defensive guard; reservations should make this impossible.
                raise HTTPException(409, "Balance changed; charge exceeds available balance")
            account.balance = money(Decimal(str(account.balance)) - amount)

        call.duration_seconds = payload.duration_seconds
        call.amount = amount
        call.status = "completed"
        call.ended_at = utcnow()
        call.disposition = payload.disposition[:30]
        db.add(Transaction(
            account_id=account.id,
            call_id=call.call_id,
            kind="call",
            amount=-amount,
            note=f"Call to {call.destination}, {seconds} billed seconds",
        ))
        db.commit()
        return {
            "success": True,
            "call_id": call.call_id,
            "billed_seconds": seconds,
            "amount": float(amount),
            "currency": "CZK",
            "balance": float(account.balance) if account.billing_type == "prepaid" else None,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


# ---- Web administration ----

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    accounts = db.scalars(select(Account).order_by(Account.number)).all()
    calls = db.scalars(select(Call).order_by(Call.started_at.desc()).limit(20)).all()
    rates = db.scalars(select(DestinationRate).order_by(DestinationRate.destination)).all()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "accounts": accounts,
            "calls": calls,
            "rates": rates,
        },
    )


@app.post("/web/accounts")
def create_account(
    number: str = Form(...), name: str = Form(""),
    billing_type: str = Form(...), balance: str = Form("0"),
    premium_allowed: Optional[str] = Form(None), db: Session = Depends(get_db)
):
    if billing_type not in ("invoice", "prepaid"):
        raise HTTPException(400, "Invalid billing type")
    if not number.isdigit() or not (3001 <= int(number) <= 4999):
        raise HTTPException(400, "Customer numbers must be in range 3001-4999")
    if db.scalar(select(Account).where(Account.number == number)):
        raise HTTPException(400, "Number already exists")
    try:
        initial_balance = money(Decimal(balance))
    except InvalidOperation:
        raise HTTPException(400, "Invalid balance")
    if initial_balance < 0:
        raise HTTPException(400, "Balance cannot be negative")
    db.add(Account(number=number, name=name, billing_type=billing_type,
                   balance=initial_balance, premium_allowed=bool(premium_allowed)))
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/web/accounts/{account_id}/update")
def update_account(
    account_id: int, name: str = Form(""), billing_type: str = Form(...),
    active: Optional[str] = Form(None), premium_allowed: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    account = db.get(Account, account_id)
    if not account:
        raise HTTPException(404, "Account not found")
    if billing_type not in ("invoice", "prepaid"):
        raise HTTPException(400, "Invalid billing type")
    account.name = name
    account.billing_type = billing_type
    account.active = bool(active)
    account.premium_allowed = bool(premium_allowed)
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/web/accounts/{account_id}/topup")
def web_topup(account_id: int, amount: str = Form(...), note: str = Form("Web top-up"),
              db: Session = Depends(get_db)):
    account = db.get(Account, account_id)
    if not account or account.billing_type != "prepaid":
        raise HTTPException(400, "Prepaid account not found")
    value = money(Decimal(amount))
    if value <= 0:
        raise HTTPException(400, "Amount must be positive")
    account.balance = money(Decimal(str(account.balance)) + value)
    db.add(Transaction(account_id=account.id, kind="topup", amount=value, note=note))
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/web/rates")
def create_rate(destination: str = Form(...), description: str = Form(""),
                price_per_minute: str = Form(...), is_premium: Optional[str] = Form(None),
                enabled: Optional[str] = Form(None), db: Session = Depends(get_db)):
    if not destination.isdigit():
        raise HTTPException(400, "Destination must contain digits only")
    if db.scalar(select(DestinationRate).where(DestinationRate.destination == destination)):
        raise HTTPException(400, "Destination already exists")
    price = Decimal(price_per_minute)
    if price < 0:
        raise HTTPException(400, "Price cannot be negative")
    db.add(DestinationRate(destination=destination, description=description,
                           price_per_minute=price, is_premium=bool(is_premium),
                           enabled=bool(enabled)))
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/web/rates/{rate_id}/update")
def update_rate(rate_id: int, description: str = Form(""),
                price_per_minute: str = Form(...), is_premium: Optional[str] = Form(None),
                enabled: Optional[str] = Form(None), db: Session = Depends(get_db)):
    rate = db.get(DestinationRate, rate_id)
    if not rate:
        raise HTTPException(404, "Rate not found")
    price = Decimal(price_per_minute)
    if price < 0:
        raise HTTPException(400, "Price cannot be negative")
    rate.description = description
    rate.price_per_minute = price
    rate.is_premium = bool(is_premium)
    rate.enabled = bool(enabled)
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/web/invoices/generate")
def generate_invoice(account_id: int = Form(...), period_from: str = Form(...),
                     period_to: str = Form(...), db: Session = Depends(get_db)):
    account = db.get(Account, account_id)
    if not account or account.billing_type != "invoice":
        raise HTTPException(400, "Invoice account not found")
    start = date.fromisoformat(period_from)
    end = date.fromisoformat(period_to)
    if end < start:
        raise HTTPException(400, "Invalid period")
    # Only completed calls not already assigned to another invoice are included.
    rows = db.execute(
        select(Call).where(
            Call.account_id == account.id,
            Call.status == "completed",
            func.date(Call.ended_at) >= start.isoformat(),
            func.date(Call.ended_at) <= end.isoformat(),
            ~Call.call_id.in_(select(InvoiceCall.call_id))
        )
    ).scalars().all()
    total = sum((Decimal(str(c.amount)) for c in rows), ZERO)
    invoice = Invoice(account_id=account.id, period_from=start, period_to=end, total=money(total))
    db.add(invoice)
    db.flush()
    for call in rows:
        db.add(InvoiceCall(invoice_id=invoice.id, call_id=call.call_id))
    db.commit()
    return RedirectResponse(f"/web/invoices/{invoice.id}", status_code=303)


@app.get("/web/invoices/{invoice_id}", response_class=HTMLResponse)
def invoice_view(invoice_id: int, request: Request, db: Session = Depends(get_db)):
    invoice = db.get(Invoice, invoice_id)
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    account = db.get(Account, invoice.account_id)
    call_ids = db.scalars(select(InvoiceCall.call_id).where(InvoiceCall.invoice_id == invoice.id)).all()
    calls = db.scalars(select(Call).where(Call.call_id.in_(call_ids)).order_by(Call.ended_at)).all() if call_ids else []
    return templates.TemplateResponse(
        request=request,
        name="invoice.html",
        context={
            "invoice": invoice,
            "account": account,
            "calls": calls,
        },
    )


@app.get("/api/v1/accounts/{number}/calls", dependencies=[Depends(require_api_key)])
def account_calls(number: str, db: Session = Depends(get_db)):
    account = db.scalar(select(Account).where(Account.number == number))
    if not account:
        raise HTTPException(404, "Account not found")
    calls = db.scalars(select(Call).where(Call.account_id == account.id).order_by(Call.started_at.desc())).all()
    return [{
        "call_id": c.call_id, "destination": c.destination, "started_at": c.started_at.isoformat(),
        "duration_seconds": c.duration_seconds, "amount": float(c.amount), "status": c.status
    } for c in calls]


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
