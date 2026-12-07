import mongomock
import pytest

from incidentpilot.db_query import DbQuery, QueryRejected


@pytest.fixture
def dbq(orders_db, config):
    return DbQuery(orders_db, config)


def test_find_counts_all_matches_but_returns_at_most_max_docs(dbq):
    result = dbq.query("orders", {"status": {"$in": ["PLACED", "FAILED"]}})
    assert result["total_matches"] == 240
    assert result["returned"] == 50


def test_finds_orders_without_discount_code(dbq):
    result = dbq.query("orders", {"discountCode": None, "status": "FAILED"})
    assert result["total_matches"] > 0
    assert all("discountCode" not in d for d in result["documents"])


def test_masks_sensitive_fields_at_any_depth(config):
    db = mongomock.MongoClient()["x"]
    db.customers.insert_one({"_id": 1, "name": "A", "Email": "a@x.io", "contact": {"phone": "123"},
                             "cards": [{"cardNumber": "4111", "brand": "visa"}]})
    doc = DbQuery(db, config).query("customers")["documents"][0]
    assert doc == {"_id": 1, "name": "A", "Email": "***", "contact": {"phone": "***"},
                   "cards": [{"cardNumber": "***", "brand": "visa"}]}


def test_read_only_aggregation(dbq):
    result = dbq.query("orders", {"status": "FAILED"}, [{"$group": {"_id": "$status", "n": {"$sum": 1}}}])
    assert result["documents"][0]["_id"] == "FAILED" and result["documents"][0]["n"] > 0


@pytest.mark.parametrize("collection, filter, pipeline", [
    ("users", {}, None),                                                     # not in the allowlist
    ("orders", {"$where": "sleep(10000)"}, None),                            # server-side JavaScript
    ("orders", {"total": {"$function": {"body": "x", "args": [], "lang": "js"}}}, None),
    ("orders", {}, [{"$out": "stolen"}]),                                    # write
    ("orders", {}, [{"$merge": {"into": "orders"}}]),                        # write
    ("orders", {}, [{"$lookup": {"from": "secrets", "as": "s"}}]),           # reads another collection
    ("orders", {}, [{"$match": {}, "$out": "x"}]),                           # two keys in one stage
    ("orders", {}, [{"$facet": {"a": [{"$out": "x"}]}}]),                    # stage not allowlisted
])
def test_rejects_anything_that_is_not_a_bounded_read(dbq, collection, filter, pipeline):
    with pytest.raises(QueryRejected):
        dbq.query(collection, filter, pipeline)
