import mongomock
import pytest

from demo.seed import seed
from tests.conftest import load_script

query_db = load_script("db-query", "query_db.py")


@pytest.fixture
def query():
    db = mongomock.MongoClient(tz_aware=True)["orders_service"]
    seed(db)
    policy = query_db.Policy(frozenset({"orders", "customers", "payments"}),
                             frozenset({"email", "phone", "cardnumber", "token"}), max_docs=5)
    return query_db.ReadOnlyQuery(db, policy)


def test_count_and_find_are_bounded(query):
    failed = query.count("orders", {"status": "FAILED"})["count"]
    assert failed > 0
    result = query.find("orders", {"status": "FAILED"}, limit=100)
    assert result["returned"] == 5 and result["total_matches"] == failed
    assert all("discountCode" not in d for d in result["documents"])  # the data condition behind the demo bug


def test_sensitive_fields_are_masked_at_any_depth(query):
    customer = query.find("customers", limit=1)["documents"][0]
    assert customer["email"] == "***" and customer["phone"] == "***"
    payment = query.describe("payments")["sample"]
    assert payment["cardNumber"] == "***" and payment["token"] == "***"
    assert query.mask({"a": [{"Email": "x"}]}) == {"a": [{"Email": "***"}]}


def test_aggregate_allows_read_only_stages(query):
    result = query.aggregate("orders", [{"$match": {"status": "FAILED"}}, {"$count": "n"}])
    assert result["documents"][0]["n"] > 0


@pytest.mark.parametrize("pipeline", [
    [{"$out": "stolen"}],
    [{"$merge": {"into": "x"}}],
    [{"$lookup": {"from": "customers", "localField": "a", "foreignField": "b", "as": "c"}}],
    [{"$match": {"$where": "sleep(1000)"}}],
    [{"$group": {"_id": None, "x": {"$accumulator": {}}}}],
    [{"$match": {}, "$limit": 1}],
])
def test_aggregate_rejects_writes_and_cross_collection_reads(query, pipeline):
    with pytest.raises(query_db.QueryRejected):
        query.aggregate("orders", pipeline)


def test_collection_allowlist_and_filter_operators(query):
    with pytest.raises(query_db.QueryRejected):
        query.count("users")
    with pytest.raises(query_db.QueryRejected):
        query.find("orders", {"$where": "true"})


def test_cli_exit_codes(monkeypatch, capsys):
    monkeypatch.delenv("INCIDENTPILOT_MONGO_URI", raising=False)
    assert query_db.main(["count", "orders"]) == 2
    monkeypatch.setenv("INCIDENTPILOT_MONGO_URI", "mongodb://localhost:1")
    monkeypatch.setenv("INCIDENTPILOT_MONGO_DB", "orders_service")
    monkeypatch.setenv("INCIDENTPILOT_ALLOWED_COLLECTIONS", "orders")
    assert query_db.main(["count", "users"]) == 3  # rejected before any connection is used
    assert "not allowed" in capsys.readouterr().err
