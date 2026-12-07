"""Code generation tests.

Generated code is only ever executed in a subprocess (never imported into the test
process), mirroring how the app's runner treats it.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from integrateai.codegen import CodegenError, comment_text, generate, py_literal
from integrateai.mapping import MappingSet, transform_record
from integrateai.specs import parse_openapi
from tests.fixtures import ada_record, case_mapping, crm_to_billing_mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def systems(crm_spec, billing_spec):
    return parse_openapi(crm_spec), parse_openapi(billing_spec)


def write(code, folder: Path) -> Path:
    for name, text in code.files().items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def run_python(args, folder: Path, extra_path: list[Path] = ()) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(str(p) for p in [folder, *extra_path])}
    return subprocess.run(
        [sys.executable, *args], cwd=folder, env=env, capture_output=True, text=True, timeout=60,
    )


def run_generated_tests(code, folder: Path) -> subprocess.CompletedProcess:
    write(code, folder)
    return run_python(["-m", "pytest", "-q", "-p", "no:cacheprovider", "test_connector.py"], folder)


def generated_transform(code, folder: Path, records: list[dict]) -> list:
    """Run connector.transform() in a subprocess on each record."""
    write(code, folder)
    (folder / "records.json").write_text(json.dumps(records), encoding="utf-8")
    script = (
        "import json, connector\n"
        "records = json.load(open('records.json'))\n"
        "print(json.dumps([connector.transform(r) for r in records]))\n"
    )
    result = run_python(["-c", script], folder)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def kitchen_sink_mapping() -> MappingSet:
    """Every transform kind, conditions and defaults; no endpoints."""
    return MappingSet.model_validate({
        "source_entity": "Customer",
        "target_entity": "AccountCreate",
        "mappings": [
            {"sources": ["full_name"], "targets": ["first_name"], "transform": "strip",
             "condition": {"field": "full_name", "op": "not_empty"}},
            {"sources": ["address.city", "address.country"], "targets": ["last_name"],
             "transform": "concat", "params": {"separator": ", "}},
            {"sources": ["id"], "targets": ["mobile"], "transform": "to_string"},
            {"sources": ["created"], "targets": ["signup_date"], "transform": "date_format",
             "params": {"to_format": "%Y-%m-%d", "from_format": "iso"}},
            {"sources": ["status"], "targets": ["plan"], "transform": "map_values",
             "params": {"values": {"active": "pro"}, "fallback": "basic"}},
            {"sources": ["email_address"], "targets": ["email"], "transform": "uppercase",
             "default": "NONE@EXAMPLE.COM"},
            {"sources": ["address.country"], "targets": ["country_code"], "transform": "lowercase",
             "condition": {"field": "address.country", "op": "in", "value": ["GB", "US"]}},
        ],
    })


# -- generated tests pass ----------------------------------------------------------


def test_generated_code_is_valid_python(systems):
    code = generate(crm_to_billing_mapping(), *systems)
    ast.parse(code.connector)
    ast.parse(code.tests)
    assert "def transform(record):" in code.connector
    assert "def sync(client=None):" in code.connector
    # plain rename is emitted without a function call
    assert "put(out, 'mobile', get_path(record, 'phone'))" in code.connector


def test_generated_tests_pass(systems, tmp_path):
    result = run_generated_tests(generate(crm_to_billing_mapping(), *systems), tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "10 passed" in result.stdout, result.stdout


def test_generated_tests_without_endpoints_pass(systems, tmp_path):
    code = generate(kitchen_sink_mapping(), *systems)
    assert "def test_sync" not in code.tests
    result = run_generated_tests(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_generated_tests_catch_a_broken_connector(systems, tmp_path):
    code = generate(crm_to_billing_mapping(), *systems)
    broken = type(code)(connector=code.connector.replace("parts=2", "parts=2, separator='-'"), tests=code.tests)
    result = run_generated_tests(broken, tmp_path)
    assert result.returncode != 0
    assert "test_transform_sample_record" in result.stdout


# -- generated code == in-app engine ---------------------------------------------------


PARITY_RECORDS = [
    ada_record(),
    ada_record() | {"address": {"country": "US"}},
    ada_record() | {"address": {"country": "FR"}, "status": "vip"},
    ada_record() | {"status": "churned"},
    ada_record() | {"full_name": "Cher", "phone": None, "address": {}},
    ada_record() | {"full_name": "Grace Brewster Hopper", "email_address": "GRACE@X.COM"},
    {"status": "active"},
    {},
]


@pytest.mark.parametrize("make_mapping", [crm_to_billing_mapping, kitchen_sink_mapping, case_mapping])
def test_generated_transform_matches_engine(systems, tmp_path, make_mapping):
    mapping = make_mapping()
    code = generate(mapping, *systems)
    assert generated_transform(code, tmp_path, PARITY_RECORDS) == [
        transform_record(mapping, r) for r in PARITY_RECORDS
    ]


# -- end to end against the real demo apps ---------------------------------------------

E2E_SCRIPT = """
import json
import httpx
from fastapi.testclient import TestClient

import connector
from demo import minibilling, minicrm


class DemoApps(httpx.BaseTransport):
    # Routes http://crm.test/... and http://billing.test/... to the in-process demo apps.
    def __init__(self):
        self.apps = {"crm.test": TestClient(minicrm.app), "billing.test": TestClient(minibilling.app)}

    def handle_request(self, request):
        headers = {"content-type": request.headers["content-type"]} if "content-type" in request.headers else {}
        reply = self.apps[request.url.host].request(
            request.method, request.url.raw_path.decode(), content=request.content, headers=headers)
        return httpx.Response(reply.status_code, content=reply.content, headers={"content-type": reply.headers.get("content-type", "")})


connector.SOURCE_BASE_URL = "http://crm.test"
connector.TARGET_BASE_URL = "http://billing.test"
report = connector.sync(httpx.Client(transport=DemoApps()))
print(json.dumps({"report": report, "accounts": [a.model_dump(mode="json") for a in minibilling.ACCOUNTS]}))
"""


def test_sync_minicrm_into_minibilling(systems, tmp_path):
    write(generate(crm_to_billing_mapping(), *systems), tmp_path)
    (tmp_path / "e2e.py").write_text(E2E_SCRIPT, encoding="utf-8")

    result = run_python(["e2e.py"], tmp_path, extra_path=[PROJECT_ROOT])

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    # Ada and Grace are active; Alan is churned and filtered out.
    assert outcome["report"] == {"read": 3, "written": 2, "skipped": 1, "failed": 0, "errors": []}
    ada, grace = outcome["accounts"]
    assert ada | {"account_id": 0} == {
        "account_id": 0, "first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com",
        "mobile": "+44 20 7946 0000", "signup_date": "2024-01-15", "plan": "basic", "country_code": "GB",
    }
    assert (grace["first_name"], grace["last_name"], grace["mobile"]) == ("Grace", "Brewster Hopper", None)


# -- safety: spec content never becomes code ----------------------------------------------


def test_hostile_spec_text_cannot_inject_code(tmp_path):
    evil = 'x"); __import__("os").system("echo pwned") #'
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Evil\nimport os; os.system('boom')", "version": "1\n2"},
        "servers": [{"url": "http://x'); import os #"}],
        "paths": {},
        "components": {"schemas": {
            "In": {"type": "object", "properties": {evil: {"type": "string", "example": "v\n'''"}}},
            "Out": {"type": "object", "properties": {"ok": {"type": "string"}}},
        }},
    }
    system = parse_openapi(spec)
    mapping = MappingSet.model_validate({
        "source_entity": "In", "target_entity": "Out",
        "mappings": [{"sources": [evil], "targets": ["ok"], "transform": "map_values",
                      "params": {"values": {"a\nb": "c'''"}}}],
    })

    code = generate(mapping, system, system)

    for source in (code.connector, code.tests):
        tree = ast.parse(source)
        called = {
            node.func.attr for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert "system" not in called
    result = run_generated_tests(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pwned" not in result.stdout


def test_py_literal_and_comment_helpers():
    assert py_literal({"a": [1, 2.5, None, True]}) == "{'a': [1, 2.5, None, True]}"
    for bad in (float("nan"), {1: "x"}, object()):
        with pytest.raises(CodegenError):
            py_literal(bad)
    assert "\n" not in comment_text("a\nb\r\x00c")


# -- templates ---------------------------------------------------------------------------


def test_custom_template_dir_overrides_one_file(systems, tmp_path):
    custom = tmp_path / "templates"
    custom.mkdir()
    (custom / "connector.py.j2").write_text(
        "# CUSTOM connector for {{ name | comment }}\n"
        "{{ runtime }}\n"
        "def transform(record):\n"
        "    out = {}\n"
        "{% for step in steps %}{% for s in step.statements %}    {{ s }}\n{% endfor %}{% endfor %}"
        "    return out\n",
        encoding="utf-8",
    )
    mapping = crm_to_billing_mapping(filters=[], source_endpoint=None, target_endpoint=None)

    code = generate(mapping, *systems, template_dir=custom)

    assert code.connector.startswith("# CUSTOM connector")
    assert "def test_transform_sample_record" in code.tests  # default tests template still used
    result = run_generated_tests(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_template_producing_invalid_python_is_rejected(systems, tmp_path):
    (tmp_path / "connector.py.j2").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(CodegenError, match="invalid Python"):
        generate(crm_to_billing_mapping(), *systems, template_dir=tmp_path)


def test_template_with_unknown_variable_is_rejected(systems, tmp_path):
    (tmp_path / "connector.py.j2").write_text("x = {{ no_such_thing }}\n", encoding="utf-8")
    with pytest.raises(CodegenError, match="no_such_thing"):
        generate(crm_to_billing_mapping(), *systems, template_dir=tmp_path)


# -- refusals ----------------------------------------------------------------------------


def test_mapping_with_errors_is_refused(systems):
    with pytest.raises(CodegenError, match="unknown source field"):
        generate(crm_to_billing_mapping(mappings=[{"sources": ["nope"], "targets": ["email"]}]), *systems)


def test_mapping_failing_on_sample_is_refused(systems):
    mapping = crm_to_billing_mapping(mappings=[{
        "sources": ["created"], "targets": ["signup_date"], "transform": "date_format",
        "params": {"from_format": "%d/%m/%Y", "to_format": "date"},
    }])
    with pytest.raises(CodegenError, match="fails on the sample record"):
        generate(mapping, *systems)
