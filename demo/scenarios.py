"""The demo `demo-orders-service` (Spring Boot + MongoDB) and its 10 incidents with known culprit commits.

`build()` creates a real git repository with dated commits. Each scenario introduces one bug in one commit.
In six of them a harmless commit to the same file lands later ("Add debug logging"), so "the newest commit
that touched the file" is the wrong answer and the diffs have to be read. It also renders each bug's log."""
import json
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from git import Actor, Repo

REPO_NAME = "demo-orders-service"
PKG = "src/main/java/com/demo/orders"
AUTHORS = [Actor("Priya Sharma", "priya@demo.example"), Actor("Lukas Meyer", "lukas@demo.example"),
           Actor("Ana Costa", "ana@demo.example"), Actor("Wei Chen", "wei@demo.example")]
START = datetime(2026, 11, 3, tzinfo=UTC)


@dataclass(frozen=True)
class Scenario:
    key: str
    cls: str
    signature: str
    good: str
    bad: str
    bug_line: str  # text on the line that throws in the buggy version
    call: str  # how OrderService calls it
    exception: str
    message: str
    commit_message: str
    decoy: bool = False  # a harmless commit to the same file follows the bug
    json_log: bool = False
    jdk_frames: tuple[str, ...] = ()  # JDK frames above the application frame

    @property
    def path(self) -> str:
        return f"{PKG}/{self.cls}.java"

    @property
    def method(self) -> str:
        return self.signature.split("(")[0].split()[-1]


SCENARIOS = [
    Scenario("missing-discount-code", "DiscountService",
             "public BigDecimal applyDiscount(BigDecimal total, String discountCode)",
             "if (discountCode == null || discountCode.isBlank()) {\n    return total;\n}\n"
             "BigDecimal rate = RATES.getOrDefault(discountCode.toUpperCase(), BigDecimal.ZERO);\n"
             "return total.subtract(total.multiply(rate));",
             "BigDecimal rate = RATES.getOrDefault(discountCode.trim().toUpperCase(), BigDecimal.ZERO);\n"
             "return total.subtract(total.multiply(rate)).setScale(2, RoundingMode.HALF_UP);",
             "discountCode.trim()", "total = discounts.applyDiscount(total, request.discountCode());",
             "java.lang.NullPointerException", 'Cannot invoke "String.trim()" because "discountCode" is null',
             "Normalize discount codes and round discounted totals", decoy=True),
    Scenario("non-terminating-division", "PricingService", "public BigDecimal unitPrice(BigDecimal packPrice, int size)",
             "return packPrice.divide(BigDecimal.valueOf(size), 2, RoundingMode.HALF_UP);",
             "return packPrice.divide(BigDecimal.valueOf(size));",
             "packPrice.divide", "BigDecimal unit = pricing.unitPrice(item.packPrice(), item.packSize());",
             "java.lang.ArithmeticException", "Non-terminating decimal expansion; no exact representable decimal result.",
             "Simplify unit price calculation"),
    Scenario("empty-warehouse-list", "InventoryService", "public String reserve(String sku, int quantity)",
             "List<String> warehouses = stock.warehousesWith(sku, quantity);\nif (warehouses.isEmpty()) {\n"
             "    throw new OutOfStockException(sku);\n}\nreturn warehouses.get(0);",
             "List<String> warehouses = stock.warehousesWith(sku, quantity);\nreturn warehouses.get(0);",
             "warehouses.get(0)", "String warehouse = inventory.reserve(item.sku(), item.quantity());",
             "java.lang.IndexOutOfBoundsException", "Index 0 out of bounds for length 0",
             "Remove redundant stock check in reserve()", decoy=True, json_log=True,
             jdk_frames=("java.base/jdk.internal.util.Preconditions.outOfBounds(Preconditions.java:100)",
                         "java.base/java.util.ArrayList.get(ArrayList.java:427)")),
    Scenario("inverted-capture-guard", "PaymentService", "public Payment capture(Payment payment)",
             'if (payment.isCaptured()) {\n    throw new IllegalStateException("Already captured: " + payment.getId());\n'
             "}\nreturn gateway.capture(payment);",
             'if (!payment.isCaptured()) {\n    throw new IllegalStateException("Already captured: " + payment.getId());\n'
             "}\nreturn gateway.capture(payment);",
             "throw new IllegalStateException", "payments.capture(order.payment());",
             "java.lang.IllegalStateException", "Already captured: pay_8f2c1a", "Guard against double capture"),
    Scenario("wrong-date-format", "ShippingService", "public LocalDate estimateDelivery(String shippedOn, int days)",
             "return LocalDate.parse(shippedOn, DateTimeFormatter.ISO_LOCAL_DATE).plusDays(days);",
             'return LocalDate.parse(shippedOn, DateTimeFormatter.ofPattern("dd/MM/yyyy")).plusDays(days);',
             "LocalDate.parse", "LocalDate eta = shipping.estimateDelivery(order.shippedOn(), 3);",
             "java.time.format.DateTimeParseException", "Text '2026-11-11' could not be parsed at index 2",
             "Support carrier date format in delivery estimates", decoy=True,
             jdk_frames=("java.base/java.time.format.DateTimeFormatter.parseResolved0(DateTimeFormatter.java:2108)",
                         "java.base/java.time.LocalDate.parse(LocalDate.java:435)")),
    Scenario("tier-parsed-as-int", "CustomerService", "public int loyaltyLevel(Customer customer)",
             "return LoyaltyTier.valueOf(customer.getTier()).level();", "return Integer.parseInt(customer.getTier());",
             "Integer.parseInt", "int level = customers.loyaltyLevel(customer);",
             "java.lang.NumberFormatException", 'For input string: "GOLD"', "Read loyalty level directly from tier",
             jdk_frames=("java.base/java.lang.NumberFormatException.forInputString(NumberFormatException.java:67)",
                         "java.base/java.lang.Integer.parseInt(Integer.java:662)")),
    Scenario("integer-cast-to-long", "InvoiceService", "public String invoiceNumber(Document order)",
             'long number = ((Number) order.get("invoiceNo")).longValue();\nreturn String.format("INV-%08d", number);',
             'long number = (Long) order.get("invoiceNo");\nreturn String.format("INV-%08d", number);',
             "(Long) order.get", "String invoice = invoices.invoiceNumber(orderDocument);",
             "java.lang.ClassCastException", "class java.lang.Integer cannot be cast to class java.lang.Long",
             "Use long invoice numbers", decoy=True, json_log=True),
    Scenario("missing-email-check", "NotificationService", "public void sendConfirmation(Customer customer, String id)",
             "if (customer.getEmail() == null || customer.getEmail().isBlank()) {\n    return;\n}\n"
             'mailer.send(customer.getEmail(), "Order " + id + " confirmed");',
             "if (customer.getEmail().isBlank()) {\n    return;\n}\n"
             'mailer.send(customer.getEmail(), "Order " + id + " confirmed");',
             "customer.getEmail().isBlank()", "notifications.sendConfirmation(customer, order.id());",
             "java.lang.NullPointerException",
             'Cannot invoke "String.isBlank()" because the return value of "Customer.getEmail()" is null',
             "Skip confirmation emails for blank addresses", decoy=True),
    Scenario("enum-spelling", "OrderStatusMapper", "public OrderStatus toStatus(String raw)",
             "return OrderStatus.fromValue(raw);", "return OrderStatus.valueOf(raw.toUpperCase());",
             "OrderStatus.valueOf", 'OrderStatus status = statusMapper.toStatus(document.getString("status"));',
             "java.lang.IllegalArgumentException", "No enum constant com.demo.orders.OrderStatus.CANCELED",
             "Use enum valueOf for status mapping", jdk_frames=("java.base/java.lang.Enum.valueOf(Enum.java:293)",)),
    Scenario("remove-while-iterating", "CartService", "public Cart merge(Cart guest, Cart account)",
             "List<CartItem> merged = new ArrayList<>(account.getItems());\nfor (CartItem item : guest.getItems()) {\n"
             "    merged.removeIf(e -> e.sku().equals(item.sku()));\n    merged.add(item);\n}\n"
             "return account.withItems(merged);",
             "List<CartItem> merged = account.getItems();\nfor (CartItem item : merged) {\n"
             "    if (guest.contains(item.sku())) {\n        merged.remove(item);\n    }\n}\n"
             "merged.addAll(guest.getItems());\nreturn account.withItems(merged);",
             "for (CartItem item : merged)", "Cart cart = carts.merge(guestCart, accountCart);",
             "java.util.ConcurrentModificationException", "", "Avoid copying cart items on merge", decoy=True,
             jdk_frames=("java.base/java.util.ArrayList$Itr.checkForComodification(ArrayList.java:1095)",
                         "java.base/java.util.ArrayList$Itr.next(ArrayList.java:1049)")),
]
DEMO_SCENARIO = SCENARIOS[0]


@dataclass
class BuiltScenario:
    scenario: Scenario
    bug_commit: str
    window_from: datetime
    window_to: datetime
    log_text: str


def render_class(sc: Scenario, buggy: bool, debug_log: bool = False) -> str:
    body = sc.bad if buggy else sc.good
    if debug_log:
        body = f'log.debug("{sc.method} called");\n' + body
    body = "\n".join(f"        {line}" for line in body.splitlines())
    return (f"package com.demo.orders;\n\nimport java.math.*;\nimport java.time.*;\nimport java.util.*;\n"
            f"import org.slf4j.Logger;\nimport org.slf4j.LoggerFactory;\nimport org.springframework.stereotype.Service;\n\n"
            f"@Service\npublic class {sc.cls} {{\n\n"
            f"    private static final Logger log = LoggerFactory.getLogger({sc.cls}.class);\n\n"
            f"    {sc.signature} {{\n{body}\n    }}\n}}\n")


def render_order_service(revision: int) -> str:
    calls = "\n".join(f"        {sc.call}" for sc in SCENARIOS)
    return (f"package com.demo.orders;\n\n// Order placement flow, revision {revision}\n@Service\n"
            "public class OrderService {\n\n    public Order placeOrder(OrderRequest request) {\n"
            "        Customer customer = customers.find(request.customerId());\n"
            f"        BigDecimal total = request.total();\n{calls}\n"
            "        return orders.save(new Order(customer, total));\n    }\n}\n")


ORDER_CONTROLLER = """package com.demo.orders;

@RestController
@RequestMapping("/orders")
public class OrderController {

    private final OrderService orderService;

    @PostMapping
    public Order create(@RequestBody OrderRequest request) {
        return orderService.placeOrder(request);
    }
}
"""


def build(dest: Path) -> list[BuiltScenario]:
    """Create the demo repository at `dest` (must not exist). Commits are deterministic."""
    repo = Repo.init(dest, initial_branch="main")
    files: dict[str, str] = {}

    def commit(changes: dict[str, str], message: str, when: datetime, author: Actor) -> str:
        for rel, content in changes.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(content, encoding="utf-8", newline="\n")
            files[rel] = content
        repo.index.add(list(changes))
        date = f"{int(when.timestamp())} +0000"
        return repo.index.commit(message, author=author, committer=author, author_date=date, commit_date=date).hexsha

    initial = {"README.md": "# demo-orders-service\n\nSpring Boot + MongoDB order service (IncidentPilot demo).\n",
               "src/main/resources/application.yml": "spring.data.mongodb.database: orders_service\n",
               f"{PKG}/OrderController.java": ORDER_CONTROLLER, f"{PKG}/OrderService.java": render_order_service(1)}
    initial |= {sc.path: render_class(sc, buggy=False) for sc in SCENARIOS}
    commit(initial, "Initial order service", START - timedelta(days=2), AUTHORS[0])

    built = []
    for i, sc in enumerate(SCENARIOS):
        day, author = START + timedelta(days=2 * i), AUTHORS[i % 4]
        bug = commit({sc.path: render_class(sc, buggy=True)}, sc.commit_message, day + timedelta(hours=10), author)
        commit({"src/main/resources/application.yml": files["src/main/resources/application.yml"] + f"# pool {i}\n"},
               "Tune connection pool settings", day + timedelta(hours=11), AUTHORS[(i + 1) % 4])
        if sc.decoy:
            commit({sc.path: render_class(sc, buggy=True, debug_log=True)}, f"Add debug logging to {sc.cls}",
                   day + timedelta(hours=13), AUTHORS[(i + 2) % 4])
        if i % 2 == 0:
            commit({f"{PKG}/OrderService.java": render_order_service(i + 2)}, "Tidy order placement flow",
                   day + timedelta(hours=14), AUTHORS[(i + 3) % 4])
        log = render_log(sc, files, first_error=day + timedelta(hours=16), seed=i)
        built.append(BuiltScenario(sc, bug, day + timedelta(hours=15), day + timedelta(days=1), log))
    repo.close()
    return built


def _line(text: str, needle: str) -> int:
    return next(n for n, line in enumerate(text.splitlines(), 1) if needle in line)


def render_log(sc: Scenario, files: dict[str, str], first_error: datetime, seed: int) -> str:
    frames = [*sc.jdk_frames,
              f"com.demo.orders.{sc.cls}.{sc.method}({sc.cls}.java:{_line(files[sc.path], sc.bug_line)})",
              f"com.demo.orders.OrderService.placeOrder(OrderService.java:"
              f"{_line(files[f'{PKG}/OrderService.java'], sc.call)})",
              f"com.demo.orders.OrderController.create(OrderController.java:{_line(ORDER_CONTROLLER, 'placeOrder')})",
              "org.springframework.web.servlet.FrameworkServlet.service(FrameworkServlet.java:885)",
              "jakarta.servlet.http.HttpServlet.service(HttpServlet.java:658)"]
    header = f"{sc.exception}: {sc.message}" if sc.message else sc.exception
    trace = "\n".join([header, *(f"\tat {f}" for f in frames)])
    rnd, out = random.Random(seed), []
    t, end = first_error - timedelta(hours=1), first_error + timedelta(hours=2)
    while t < end:
        t += timedelta(seconds=rnd.randint(40, 400))
        if t >= first_error and rnd.random() < 0.35:
            out.append(_entry(sc, t, "ERROR", "o.a.c.c.C.[.[.[/].[dispatcherServlet]",
                              f"Servlet.service() threw exception [Request processing failed: {header}]", trace))
        else:
            out.append(_entry(sc, t, "INFO", "c.d.orders.OrderController", f"Order ord_{rnd.randint(10000, 99999)} placed"))
    return "\n".join(out) + "\n"


def _entry(sc: Scenario, t: datetime, level: str, logger: str, message: str, trace: str = "") -> str:
    ts = t.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    if sc.json_log:
        return json.dumps({"@timestamp": ts, "level": level, "logger_name": logger, "message": message}
                          | ({"stack_trace": trace} if trace else {}))
    line = f"{ts} {level:>5} 1 --- [demo-orders-service] [nio-8080-exec-3] {logger:<40} : {message}"
    return line + (f"\n\n{trace}" if trace else "")
