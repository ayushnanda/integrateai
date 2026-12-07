"""MiniCRM: a tiny sample *source* system (customers + contacts)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field


class Address(BaseModel):
    city: str | None = None
    country: str | None = Field(default=None, description="ISO 3166 alpha-2 code", examples=["GB"])


class Customer(BaseModel):
    id: int
    full_name: str = Field(description="First and last name in one string", examples=["Ada Lovelace"])
    email_address: str = Field(examples=["ada@example.com"])
    phone: str | None = Field(default=None, examples=["+44 20 7946 0000"])
    created: datetime = Field(description="When the customer was created (UTC)")
    status: str = Field(default="active", description="active | churned", examples=["active"])
    address: Address = Address()


class Contact(BaseModel):
    id: int
    customer_id: int
    name: str
    email_address: str
    role: str | None = None


app = FastAPI(
    title="MiniCRM",
    version="1.0.0",
    description="Sample CRM with customers and their contacts.",
    servers=[{"url": "http://127.0.0.1:8001"}],
)

CUSTOMERS = [
    Customer(
        id=1, full_name="Ada Lovelace", email_address="ada@example.com", phone="+44 20 7946 0000",
        created=datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc),
        address=Address(city="London", country="GB"),
    ),
    Customer(
        id=2, full_name="Grace Brewster Hopper", email_address="grace@example.com",
        created=datetime(2024, 3, 2, 8, 0, tzinfo=timezone.utc),
        address=Address(city="New York", country="US"),
    ),
    Customer(
        id=3, full_name="Alan Turing", email_address="alan@example.com", status="churned",
        created=datetime(2023, 11, 20, 16, 45, tzinfo=timezone.utc),
    ),
]
CONTACTS = [
    Contact(id=1, customer_id=1, name="Charles Babbage", email_address="charles@example.com", role="advisor"),
]


@app.get("/customers", response_model=list[Customer], operation_id="listCustomers")
def list_customers() -> list[Customer]:
    return CUSTOMERS


@app.get("/customers/{customer_id}", response_model=Customer, operation_id="getCustomer")
def get_customer(customer_id: int) -> Customer:
    for customer in CUSTOMERS:
        if customer.id == customer_id:
            return customer
    raise HTTPException(status_code=404, detail="customer not found")


@app.get("/contacts", response_model=list[Contact], operation_id="listContacts")
def list_contacts() -> list[Contact]:
    return CONTACTS
