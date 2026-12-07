"""Deterministic demo data for the orders database (the one the agent inspects read-only).
After the discount bug ships (2026-11-03 10:00 UTC), orders without a discount code fail."""
import random
from datetime import UTC, datetime, timedelta

BUG_SHIPPED = datetime(2026, 11, 3, 10, tzinfo=UTC)


def seed(db, seed: int = 7) -> dict[str, int]:
    rnd = random.Random(seed)
    for name in ("orders", "customers", "payments"):
        db[name].delete_many({})
    customers = [{"_id": f"cus_{i:04d}", "name": f"Customer {i}", "email": f"customer{i}@example.com",
                  "phone": f"+1-555-01{i:02d}", "tier": rnd.choice(["SILVER", "GOLD"])} for i in range(60)]
    orders, payments = [], []
    for i in range(240):
        created = BUG_SHIPPED - timedelta(days=1) + timedelta(minutes=12 * i)
        code = rnd.choice(["WELCOME10", "VIP20", None])
        failed = created >= BUG_SHIPPED and code is None
        order = {"_id": f"ord_{10000 + i}", "customerId": rnd.choice(customers)["_id"], "createdAt": created,
                 "total": round(rnd.uniform(15, 400), 2), "status": "FAILED" if failed else "PLACED"}
        if code:
            order["discountCode"] = code
        orders.append(order)
        if not failed:
            payments.append({"_id": f"pay_{10000 + i}", "orderId": order["_id"], "amount": order["total"],
                             "cardNumber": f"4111-****-****-{rnd.randint(1000, 9999)}", "token": f"tok_{i:06d}"})
    db.customers.insert_many(customers)
    db.orders.insert_many(orders)
    db.payments.insert_many(payments)
    return {"customers": len(customers), "orders": len(orders), "payments": len(payments)}
