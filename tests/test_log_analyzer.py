import json
from datetime import UTC, datetime

from incidentpilot.log_analyzer import analyze_file, group_errors, normalize, parse_lines, search_file

NPE = 'java.lang.NullPointerException: Cannot invoke "String.trim()" because "discountCode" is null'


def spring_error(ts: str, line: int, order: str) -> str:
    return f"""{ts} ERROR 1 --- [orders] [exec-1] o.a.c.c.C.[.[.[/].[dispatcherServlet] : Failed for {order}
jakarta.servlet.ServletException: Request processing failed: {NPE}
\tat org.springframework.web.servlet.FrameworkServlet.processRequest(FrameworkServlet.java:1022)
Caused by: {NPE}
\tat com.demo.orders.DiscountService.applyDiscount(DiscountService.java:{line})
\tat com.demo.orders.OrderService.lambda$placeOrder$3(OrderService.java:40)
\tat com.demo.orders.OrderController.create(OrderController.java:18)
\tat com.demo.orders.Audit.wrap(Audit.java:9)
\tat java.base/jdk.internal.reflect.DirectMethodHandleAccessor.invoke(DirectMethodHandleAccessor.java:103)
\t... 48 common frames omitted"""


LOG = "\n".join([
    "2026-11-20T09:59:00.000Z  INFO 1 --- [orders] [main] c.d.o.OrdersApplication : Started",
    spring_error("2026-11-20T10:05:01.120Z", 17, "ord_123"),
    spring_error("2026-11-20T10:07:12.500+00:00", 19, "ord_98765"),  # other line number and order id
    "2026-11-20 10:08:00,250 [exec-3] ERROR c.d.o.InventoryService - Reservation failed",
    "java.lang.IndexOutOfBoundsException: Index 0 out of bounds for length 0",
    "\tat java.base/java.util.ArrayList.get(ArrayList.java:427)",
    "\tat com.demo.orders.InventoryService.reserve(InventoryService.java:14)",
    json.dumps({"@timestamp": "2026-11-20T10:09:00.000Z", "level": "ERROR", "logger_name": "c.d.o.InvoiceService",
                "message": "Invoice failed", "stack_trace": "java.lang.ClassCastException: Integer to Long\n"
                "\tat com.demo.orders.InvoiceService.invoiceNumber(InvoiceService.java:12)"}),
    "2026-11-21T00:00:01.000Z ERROR 1 --- [orders] [exec-1] c.d.o.OrderService : outside the window",
])
DAY = (datetime(2026, 11, 20, 10, tzinfo=UTC), datetime(2026, 11, 20, 23, tzinfo=UTC))


def test_parses_spring_logback_and_json_lines():
    entries = parse_lines(LOG.splitlines())
    assert [e.level for e in entries] == ["INFO", "ERROR", "ERROR", "ERROR", "ERROR", "ERROR"]
    assert entries[1].timestamp == datetime(2026, 11, 20, 10, 5, 1, 120000, tzinfo=UTC)
    assert entries[1].logger == "o.a.c.c.C.[.[.[/].[dispatcherServlet]"
    assert entries[1].exception_type == "java.lang.NullPointerException"  # the root cause, not the wrapper
    assert (entries[3].logger, entries[3].message) == ("c.d.o.InventoryService", "Reservation failed")
    assert (entries[4].logger, entries[4].exception_type) == ("c.d.o.InvoiceService", "java.lang.ClassCastException")


def test_groups_by_exception_and_app_frames_ignoring_line_numbers_and_ids():
    groups = group_errors(parse_lines(LOG.splitlines()), *DAY)
    assert len(groups) == 3  # the two NPEs merge, the error after the window is dropped
    npe = groups[0]
    assert npe.count == 2
    assert npe.signature == ("java.lang.NullPointerException | com.demo.orders.DiscountService.applyDiscount | "
                             "com.demo.orders.OrderService.lambda$placeOrder$<n> | com.demo.orders.OrderController.create")
    assert (npe.first_seen.minute, npe.last_seen.minute) == (5, 7)
    assert npe.files_in_trace == ["DiscountService.java", "OrderService.java", "OrderController.java", "Audit.java"]
    inventory = next(g for g in groups if "IndexOutOfBounds" in g.exception_type)
    assert inventory.files_in_trace == ["InventoryService.java"]  # the JDK frame is ignored


def test_normalize():
    assert normalize("order 507f1f77bcf86cd799439011 user 3f2504e0-4f89-11d3-9a0c-0305e82c3301 n=42") == \
        "order <id> user <uuid> n=<n>"


def test_file_helpers(tmp_path):
    path = tmp_path / "app.log"
    path.write_text(LOG, encoding="utf-8")
    assert len(analyze_file(path)) == 4
    hits = search_file(path, "indexoutofbounds")
    assert len(hits) == 1 and hits[0].startswith("23: java.lang.IndexOutOfBoundsException")
    assert len(search_file(path, "at ", limit=3)) == 3


def test_every_demo_incident_gives_one_group_pointing_at_the_buggy_class(demo):
    for b in demo.built:
        groups = group_errors(parse_lines(b.log_text.splitlines()), b.window_from, b.window_to)
        assert len(groups) == 1, b.scenario.key
        assert groups[0].exception_type == b.scenario.exception
        assert groups[0].files_in_trace[0] == f"{b.scenario.cls}.java"
