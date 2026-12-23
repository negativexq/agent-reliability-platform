"""What nobody can store or read gets an answer that says so, never a 500: NUL, half of a surrogate
pair, NaN, numbers without end, a thousand levels of nesting. Over every route the API has, so a new
one is covered the day it is written."""

import json
import re

import pytest
from agentrel_api.main import app
from agentrel_api.modules.tracing.normalize import normalize_span
from fastapi.testclient import TestClient

from tests.conftest import ADMIN

pytestmark = pytest.mark.integration

HEADERS = {"Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"}
ID = "00000000-0000-0000-0000-000000000000"
HUGE = 10**30
# sent as they are written here: JSON can escape what Python's encoder would refuse
BAD = {
    "nul": '"a\\u0000b"',
    "surrogate": '"a\\ud800b"',
    "nan": "NaN",
    "infinity": "-Infinity",
    "huge": str(HUGE),
    "deep": "[" * 900 + "]" * 900,
}
TELEMETRY = {"/api/v1/traces/ingest", "/api/v1/traces/otlp"}


@pytest.fixture
def raw(api):
    with TestClient(app, raise_server_exceptions=False) as c:
        c.headers.update(HEADERS)
        yield c


def _routes(*methods):
    doc = app.openapi()
    for path, ops in doc["paths"].items():
        for method, op in ops.items():
            if method in methods:
                yield method, re.sub(r"\{[^}]+\}", ID, path), op, doc


def _resolve(schema, doc):
    while "$ref" in schema:
        schema = doc["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    for part in schema.get("anyOf", []) + schema.get("oneOf", []) + schema.get("allOf", []):
        if part.get("type") != "null":
            return _resolve(part, doc)
    return schema


def _example(schema, doc, depth=0):
    """The smallest value the schema takes."""
    s = _resolve(schema, doc)
    if "const" in s or "enum" in s:
        return s.get("const", (s.get("enum") or [None])[0])
    kind = s.get("type")
    if kind == "object" and depth < 6:
        props = s.get("properties", {})
        return {k: _example(props[k], doc, depth + 1) for k in s.get("required", []) if k in props}
    if kind == "array":
        return [_example(s.get("items", {}), doc, depth + 1)] * s.get("minItems", 0)
    if kind in ("integer", "number"):
        return s.get("minimum", 1)
    if kind == "string":
        if s.get("format") == "uuid":
            return ID
        return "x" * max(3, s.get("minLength", 1))
    return kind == "boolean" or None


def test_no_route_answers_500_to_a_body_nobody_can_store(raw):
    failed, tried = [], 0
    for method, path, op, doc in _routes("post", "put", "patch"):
        content = (op.get("requestBody") or {}).get("content", {})
        if "application/json" not in content or path in TELEMETRY:
            continue
        schema = _resolve(content["application/json"]["schema"], doc)
        base = _example(schema, doc)
        for field in schema.get("properties", {}):
            for name, bad in BAD.items():
                rest = {**base, field: "@"} if isinstance(base, dict) else {field: "@"}
                body = json.dumps(rest).replace('"@"', bad, 1)
                r = raw.request(method, path, content=body)
                tried += 1
                if r.status_code >= 500:
                    failed.append(f"{method} {path} {field}={name}: {r.status_code}")
                elif name != "huge":  # refused before anything looks at the rest
                    assert r.status_code in (400, 422), (path, field, name, r.status_code)
    assert not failed, "\n".join(failed)
    assert tried > 1000


def test_no_route_answers_500_to_an_address_nobody_can_store(raw):
    failed, tried = [], 0
    for method, path, op, _ in _routes("get", "delete"):
        if method == "delete" and ID not in path:
            continue
        queries = [
            {p["name"]: bad}
            for p in op.get("parameters", [])
            if p["in"] == "query"
            for bad in ("a\0b", str(HUGE), "-1", "x" * 5000, "NaN", "%", "[")
        ]
        for params in [{}, *queries]:
            r = raw.request(method, path, params=params)
            tried += 1
            if r.status_code >= 500:
                failed.append(f"{method} {path} {params}: {r.status_code}"[:200])
        if ID in path:
            assert raw.request(method, path.replace(ID, "a%00b", 1)).status_code in (404, 422), path
    assert not failed, "\n".join(failed)
    assert tried > 300


def _span(n, **kw):
    return {
        "trace_id": f"{n:032x}",
        "span_id": f"{n:016x}",
        "name": f"s{n}",
        "start_time": "2026-01-01T00:00:00Z",
        "attributes": {},
        **kw,
    }


UNREADABLE = {
    "time beyond the calendar": '"start_time": "99999999999999999999999"',
    "time before anything": '"start_time": -1e300',
    "time is no time": '"start_time": NaN',
    "no trace": '"trace_id": "xyz"',
    "attributes are a list": '"attributes": [1]',
}
CLEANED = {
    "nul": '"attributes": {"output.message": "a\\u0000b"}',
    "nul in a key": '"attributes": {"a\\u0000b": 1}',
    "surrogate": '"attributes": {"output.message": "a\\ud800b"}',
    "nan": '"attributes": {"score": NaN, "other": -Infinity}',
    "deep": '"attributes": {"x": ' + "[" * 900 + "]" * 900 + "}",
    "tokens without end": f'"attributes": {{"gen_ai.usage.input_tokens": {HUGE}}}',
    "fewer than no tokens": '"attributes": {"gen_ai.usage.input_tokens": -5}',
    "name": '"name": "a\\u0000b"',
}


def _with(n, member):
    base = {k: v for k, v in _span(n).items() if f'"{k}"' != member.split(":")[0]}
    return json.dumps(base)[:-1] + ", " + member + "}"


def test_one_bad_span_does_not_take_the_others_with_it(raw, api):
    bad = [_with(n, m) for n, m in enumerate(UNREADABLE.values(), 100)] + ["5", "null"]
    mended = [_with(n, m) for n, m in enumerate(CLEANED.values(), 200)]
    body = f'{{"spans": [{json.dumps(_span(1))}, {", ".join([*bad, *mended])}, {json.dumps(_span(2))}]}}'
    r = raw.post("/api/v1/traces/ingest", content=body)
    assert r.status_code == 202, r.text
    out = r.json()
    assert out["accepted_spans"] == 2 + len(mended) and out["rejected_spans"] == len(bad)
    assert [x["span"] for x in out["rejected"]] == list(range(1, len(bad) + 1))
    assert all(x["reason"] for x in out["rejected"])

    def attrs(name):
        [span] = api.get(f"/traces/{200 + list(CLEANED).index(name):032x}")["spans"]
        return span

    assert attrs("nul")["attributes"]["output.message"] == "a\ufffdb" == attrs("name")["name"]
    assert attrs("surrogate")["attributes"]["output.message"] == "a\ufffdb"
    assert attrs("nan")["attributes"] == {"score": "nan", "other": "-inf"}
    assert "nested too deeply" in str(attrs("deep")["attributes"])
    for name in ("tokens without end", "fewer than no tokens"):  # not known is not a count
        assert attrs(name)["input_tokens"] is None

    r = raw.post("/api/v1/traces/ingest", content=f'{{"spans": [{bad[0]}]}}')  # nothing left to store
    assert r.status_code == 422 and "bad timestamp" in r.text


def _otlp(n, start="1767225600000000000", value='{"stringValue": "ok"}'):
    return (
        f'{{"traceId": "{n:032x}", "spanId": "{n:016x}", "name": "s", "startTimeUnixNano": "{start}",'
        f' "attributes": [{{"key": "k", "value": {value}}}]}}'
    )


def test_otlp_says_how_many_spans_it_did_not_take(raw, api):
    deep = '{"arrayValue": {"values": [' * 300 + '{"stringValue": "x"}' + "]}}" * 300
    spans = [
        _otlp(1),
        _otlp(2, start="9" * 30),
        _otlp(3, value='{"stringValue": "a\\u0000b"}'),
        _otlp(4, value='{"intValue": "many"}'),
        _otlp(5, value=deep),
    ]
    body = f'{{"resourceSpans": [{{"scopeSpans": [{{"spans": [{", ".join(spans)}]}}]}}]}}'
    r = raw.post("/api/v1/traces/otlp", content=body)
    assert r.status_code == 202, r.text
    assert r.json()["accepted_spans"] == 3 and r.json()["partialSuccess"]["rejectedSpans"] == 2
    assert "bad timestamp" in r.json()["partialSuccess"]["errorMessage"]
    assert api.get(f"/traces/{1:032x}")["spans"][0]["attributes"] == {"k": "ok"}


def test_the_protobuf_answer_counts_them_too(raw):
    from tests.unit.test_otlp_protobuf import NOW, _pb_request

    h = {"Content-Type": "application/x-protobuf"}
    r = raw.post("/api/v1/otlp/v1/traces", content=_pb_request((1, NOW), (2, 2**64 - 1)), headers=h)
    assert r.status_code == 200 and b"bad timestamp" in r.content
    r = raw.post("/api/v1/otlp/v1/traces", content=_pb_request((3, NOW)), headers=h)
    assert r.status_code == 200 and r.content == b""


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("x.csv", "ad,şehir\n1,İzmir".encode("iso-8859-9")),
        ("x.csv", b'id,input\na,"{\x00}"'),
        ("x.json", b"null"),
        ("x.json", b"5"),
        ("x.json", b'{"items": 5}'),
        ("x.jsonl", b'{"id": "a", "input": {"message": "a\\u0000b"}}'),
        ("x.jsonl", b'{"id": "a", "input": {"score": NaN}}'),
        ("x.jsonl", b"[1]\n5"),
    ],
)
def test_a_dataset_file_nobody_can_read_says_why(raw, api, name, content):
    ds = api.post("/datasets", {"slug": "bad", "name": "bad"})
    h = {k: v for k, v in HEADERS.items() if k != "Content-Type"}
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.post(f"/api/v1/datasets/{ds['id']}/import", files={"file": (name, content)}, headers=h)
    assert r.status_code == 422 and len(r.json()["error"]["message"]) > 10, r.text


@pytest.mark.parametrize(
    "fmt, content",
    [
        ("json", "{"),
        ("json", "[5]"),
        ("jsonl", "5"),
        ("jsonl", "{"),
        ("json", '[{"id": "a\\u0000"}]'),
        ("csv", "id\na\x00"),
    ],
)
def test_a_calibration_import_nobody_can_read_says_why(raw, api, fmt, content):
    cs = api.post("/calibration-sets", {"slug": "bad", "name": "bad", "criterion": "task_completion"})
    body = {"format": fmt, "content": content}
    r = raw.post(f"/api/v1/calibration-sets/{cs['id']}/import", content=json.dumps(body))
    assert r.status_code == 422, r.text


BOMB = "a: &a [x, x, x, x, x, x, x, x, x, x]\n" + "\n".join(
    f"{chr(98 + i)}: &{chr(98 + i)} [{', '.join([f'*{chr(97 + i)}'] * 10)}]" for i in range(8)
)


@pytest.mark.parametrize("path", ["scenarios", "policies"])
@pytest.mark.parametrize(
    "source", [BOMB, "a: &a [*a]", 'id: "a\\0b"', "id: x\nquality: {task_success_rate: {min: .nan}}"]
)
def test_yaml_that_cannot_be_stored_gets_a_short_answer(raw, path, source):
    r = raw.post(f"/api/v1/{path}", content=json.dumps({"yaml": source}))
    assert r.status_code == 422 and len(r.content) < 100_000, (r.status_code, len(r.content))


def test_what_a_sender_marks_does_not_hide_what_the_platform_finds():
    many = [{"type": "phone", "preview": f"…{i}", "path": "x"} for i in range(60)]
    span = _span(1, attributes={"output.message": "kart 4111 1111 1111 1111", "agentrel.redactions": many})
    marks = normalize_span(span)["attributes"]["agentrel.redactions"]
    assert "card" in " ".join(m["type"] for m in marks) and len(marks) == 51
    # and 60 finds of one kind do not hide the one of another
    phones = " ".join(["TR33 0006 1005 1978 6457 8413 26"] * 60)
    span = _span(1, attributes={"a": phones, "output.message": "kart 4111 1111 1111 1111"})
    marks = normalize_span(span)["attributes"]["agentrel.redactions"]
    assert len({m["type"] for m in marks}) == 2 and len(marks) == 50
