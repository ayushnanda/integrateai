import json
from datetime import UTC, datetime

from tests.conftest import load_script

analyzer = load_script("log-analyzer", "analyze_logs.py")

SPRING = """\
2026-11-03T16:00:00.123Z  INFO 1 --- [main] c.d.o.OrderController : placing order
2026-11-03T16:00:01.000Z ERROR 1 --- [http-nio-8080-exec-1] o.a.c.c.C.[.[.[/].[dispatcherServlet] : Servlet failed
java.lang.NullPointerException: Cannot invoke "String.isBlank()" because "code" is null
\tat com.demo.orders.DiscountService.applyDiscount(DiscountService.java:14)
\tat com.demo.orders.OrderService.placeOrder(OrderService.java:22)
\tat org.springframework.web.servlet.FrameworkServlet.service(FrameworkServlet.java:897)
2026-11-03T16:05:01.000Z ERROR 1 --- [http-nio-8080-exec-2] o.a.c.c.C.[.[.[/].[dispatcherServlet] : Servlet failed
java.lang.NullPointerException: Cannot invoke "String.isBlank()" because "code" is null
\tat com.demo.orders.DiscountService.applyDiscount(DiscountService.java:14)
\tat com.demo.orders.OrderService.placeOrder(OrderService.java:22)
2026-11-03T16:06:00.000Z ERROR 1 --- [exec-3] c.d.o.PaymentService : Payment declined id=4411
"""


def test_groups_errors_by_signature(tmp_path):
    log = tmp_path / "app.log"
    log.write_text(SPRING, encoding="utf-8")
    total, groups = analyzer.analyze(log)
    assert total == 4
    npe = groups[0]
    assert npe.exception_type == "java.lang.NullPointerException"
    assert npe.count == 2
    assert npe.first_seen == datetime(2026, 11, 3, 16, 0, 1, tzinfo=UTC)
    assert npe.files_in_trace[:2] == ["DiscountService.java", "OrderService.java"]
    assert "FrameworkServlet" not in " ".join(npe.files_in_trace)  # framework frames are not application files


def test_window_filters_errors(tmp_path):
    log = tmp_path / "app.log"
    log.write_text(SPRING, encoding="utf-8")
    _, groups = analyzer.analyze(log, start=datetime(2026, 11, 3, 16, 4, tzinfo=UTC))
    assert sum(g.count for g in groups if g.exception_type.endswith("NullPointerException")) == 1


def test_json_lines(tmp_path):
    line = {"@timestamp": "2026-11-03T16:00:00Z", "level": "ERROR", "logger_name": "c.d.o.X", "message": "boom",
            "stack_trace": "java.lang.IllegalStateException: boom\n\tat com.demo.orders.X.run(X.java:3)"}
    log = tmp_path / "app.json"
    log.write_text(json.dumps(line) + "\n", encoding="utf-8")
    _, groups = analyzer.analyze(log)
    assert groups[0].exception_type == "java.lang.IllegalStateException"
    assert groups[0].files_in_trace == ["X.java"]


def test_normalize_masks_variable_parts():
    a = analyzer.normalize("order 12345 failed, doc 65a1f0c2e4b0a1b2c3d4e5f6, req 123e4567-e89b-12d3-a456-426614174000")
    b = analyzer.normalize("order 7 failed, doc 0123456789abcdef01234567, req 00000000-0000-0000-0000-000000000000")
    assert a == b == "order <n> failed, doc <id>, req <uuid>"


def test_demo_log_points_at_the_buggy_file(demo_log, demo):
    _, groups = analyzer.analyze(demo_log, demo.window_from, demo.window_to)
    assert groups[0].files_in_trace[0] == demo.scenario.path.rsplit("/", 1)[1]


def test_cli_analyze_and_search(tmp_path, monkeypatch, capsys):
    log = tmp_path / "app.log"
    log.write_text(SPRING, encoding="utf-8")
    monkeypatch.setenv("INCIDENTPILOT_LOG_FILE", str(log))
    assert analyzer.main(["analyze", "--top", "1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total_entries"] == 4 and len(out["error_groups"]) == 1
    assert analyzer.main(["search", "declined"]) == 0
    assert "Payment declined" in json.loads(capsys.readouterr().out)["matches"][0]


def test_cli_requires_log_file(monkeypatch, capsys):
    monkeypatch.delenv("INCIDENTPILOT_LOG_FILE", raising=False)
    assert analyzer.main(["analyze"]) == 2
