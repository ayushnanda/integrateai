import json
from types import SimpleNamespace

import mongomock
import pytest

from demo.scenarios import REPO_NAME, build
from demo.seed import seed
from incidentpilot.agent import Incident
from incidentpilot.config import Config


@pytest.fixture(scope="session")
def demo(tmp_path_factory):
    """The demo repository with its 10 incidents, built once."""
    repos = tmp_path_factory.mktemp("repos")
    return SimpleNamespace(repos=repos, built=build(repos / REPO_NAME))


@pytest.fixture
def config(demo, tmp_path) -> Config:
    return Config(repos_dir=demo.repos, reports_dir=tmp_path / "rca", fallbacks=False,
                  masked_fields=["email", "phone", "token", "cardNumber"])


@pytest.fixture
def orders_db(config):
    db = mongomock.MongoClient(tz_aware=True)[config.database]
    seed(db)
    return db


@pytest.fixture
def incident(demo, tmp_path) -> Incident:
    b = demo.built[0]
    log = tmp_path / "orders.log"
    log.write_text(b.log_text, encoding="utf-8")
    return Incident("Checkout failing", REPO_NAME, log, REPO_NAME, b.window_from, b.window_to)


# ---- scripted stand-in for anthropic.Anthropic() -------------------------------------------------
def _usage():
    return SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def final(payload, stop_reason="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)], usage=_usage())


def tools(*calls):
    blocks = [SimpleNamespace(type="tool_use", id=f"toolu_{i}", name=name, input=args)
              for i, (name, args) in enumerate(calls)]
    return SimpleNamespace(stop_reason="tool_use", content=blocks, usage=_usage())


class FakeClaude:
    """Replies with scripted responses in order (the last one repeats) and records every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.requests.append(params | {"messages": list(params["messages"])})
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


def rca(commit_id: str, **changes) -> dict:
    return {"summary": "Checkout fails for orders without a discount code.",
            "root_cause": "applyDiscount() calls discountCode.trim() without a null check.",
            "root_cause_file": "src/main/java/com/demo/orders/DiscountService.java",
            "evidence": ["NPE at DiscountService.java:13", "the commit removed the null guard"],
            "confidence": 0.9, "suggested_fix": "Restore the null/blank check.",
            "suggested_patch": "--- a/DiscountService.java\n+++ b/DiscountService.java\n@@ -1 +1 @@\n-a\n+b\n",
            "tests_to_add": ["applyDiscount returns the total when discountCode is null"],
            "suspect_commits": [{"commit_id": commit_id, "reason": "removed the null guard", "score": 0.95}]} | changes
