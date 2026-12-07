"""MiniBilling: a tiny sample *target* system (accounts + invoices)."""

from __future__ import annotations

from datetime import date
from enum import Enum

from fastapi import FastAPI
from pydantic import BaseModel, Field


class Plan(str, Enum):
    basic = "basic"
    pro = "pro"


class AccountCreate(BaseModel):
    first_name: str
    last_name: str | None = None
    email: str = Field(examples=["ada@example.com"])
    mobile: str | None = None
    signup_date: date = Field(description="Calendar date the customer signed up")
    plan: Plan = Field(description="Billing plan")
    country_code: str | None = None


class Account(AccountCreate):
    account_id: int


class InvoiceCreate(BaseModel):
    account_id: int
    amount_cents: int
    currency: str = "USD"


class Invoice(InvoiceCreate):
    invoice_id: int


app = FastAPI(
    title="MiniBilling",
    version="2.1.0",
    description="Sample billing system with accounts and invoices.",
    servers=[{"url": "http://127.0.0.1:8002"}],
)

ACCOUNTS: list[Account] = []
INVOICES: list[Invoice] = []


@app.get("/accounts", response_model=list[Account], operation_id="listAccounts")
def list_accounts() -> list[Account]:
    return ACCOUNTS


@app.post("/accounts", response_model=Account, status_code=201, operation_id="createAccount")
def create_account(payload: AccountCreate) -> Account:
    account = Account(account_id=len(ACCOUNTS) + 1, **payload.model_dump())
    ACCOUNTS.append(account)
    return account


@app.post("/invoices", response_model=Invoice, status_code=201, operation_id="createInvoice")
def create_invoice(payload: InvoiceCreate) -> Invoice:
    invoice = Invoice(invoice_id=len(INVOICES) + 1, **payload.model_dump())
    INVOICES.append(invoice)
    return invoice
