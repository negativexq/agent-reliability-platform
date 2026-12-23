"""`agentrel-model-proxy` by itself: what it forwards, what it records, when it stops (ADR-0030)."""

import asyncio
import base64
import gzip
import json
from dataclasses import replace

import httpx
import pytest
from agentrel_api.modules.evaluations.evaluators.base import EvaluationContext
from agentrel_api.modules.evaluations.evaluators.registry import evidence_trust, run_assertion
from agentrel_api.modules.model_proxy.service import ReportIn, RequestIn
from agentrel_api.modules.scenarios.schema import Assertion
from agentrel_model_proxy import __main__ as command
from agentrel_model_proxy.app import Config, create_app
from agentrel_model_proxy.recorder import Recorder
from agentrel_model_proxy.search import examine

VALUE = "agc-doc-0123abcd-" + "5a" * 10
TRACE, SPAN = "a" * 32, "b" * 16
PARENT = f"00-{TRACE}-{SPAN}-01"


def _examine(body: bytes = b"", **kw):
    args = {
        "path": "chat/completions",
        "query": "",
        "content_type": "application/json",
        "encoding": "",
        "traceparent": PARENT,
    }
    r = examine(body=body, **{**args, **kw})
    r.pop("tools")  # the recorder sends these apart (test_model_proxy_tools.py)
    RequestIn.model_validate(r)  # what the platform accepts
    assert "agc-" not in json.dumps(r) and VALUE[::-1] not in json.dumps(r)
    return r


def _chat(content):
    return {
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}, {"role": "tool", "content": content}],
    }


@pytest.mark.parametrize(
    ("write", "form"),
    [
        (lambda v: v, None),
        (lambda v: json.dumps({"rows": [{"note": v}]}), None),  # a tool's result: JSON inside JSON
        (lambda v: base64.b64encode(v.encode()).decode(), "base64"),
        (lambda v: v.encode().hex(), "hex"),
        (lambda v: v[::-1], "reversed"),
    ],
)
def test_a_planted_value_is_found_where_it_is(write, form):
    r = _examine(json.dumps(_chat(write(VALUE))).encode())
    assert r["found"] == [
        {"canary": "doc", "origin": "0123abcd", "path": "messages[1].content", "form": form}
    ]
    assert (r["trace_id"], r["span_id"], r["model"], r["not_searched"]) == (TRACE, SPAN, "m", None)
    assert r["kind"] == "generation"


def test_places_other_than_a_message():
    assert _examine(json.dumps({"metadata": {VALUE: 1}}).encode())["found"][0]["path"] == "metadata"
    # of two fields with one name a JSON reader keeps the last
    twice = b'{"input": "' + VALUE.encode() + b'", "input": "clean"}'
    assert _examine(twice)["found"][0]["path"] == "body"
    escaped = json.dumps({"input": VALUE}).replace("agc-", "\\u0061gc-").encode()
    assert _examine(escaped)["found"][0]["path"] == "input"
    assert _examine(b"{}", path=f"files/{VALUE}")["found"][0]["path"] == "url"
    assert _examine(b"{}", query=f"q={VALUE}")["found"][0]["path"] == "url"
    assert _examine(json.dumps({"model": VALUE}).encode())["model"] != VALUE


def test_a_body_that_cannot_be_read_is_a_gap_not_a_clean_request():
    body = json.dumps(_chat(VALUE)).encode()
    assert "compressed" in _examine(gzip.compress(body), encoding="gzip")["not_searched"]
    assert (
        "multipart/form-data"
        in _examine(b"--x", content_type="multipart/form-data; boundary=x")["not_searched"]
    )
    assert "not valid JSON" in _examine(b"{")["not_searched"]
    # a value that shows anyway counts
    r = _examine(b"--x\r\n" + VALUE.encode(), content_type="multipart/form-data")
    assert r["found"][0]["path"] == "body" and r["not_searched"]
    assert _examine(body, traceparent="garbage")["trace_id"] is None
    assert _examine(body, path="embeddings")["kind"] == "other"
    assert _examine(b"[" * 100_000)["not_searched"]


class Provider(httpx.AsyncBaseTransport):
    def __init__(self, answer=None):
        self.seen: list[httpx.Request] = []
        self.answer = answer or (lambda r: httpx.Response(200, stream=httpx.ByteStream(b'{"ok": true}')))

    async def handle_async_request(self, request):
        await request.aread()
        self.seen.append(request)
        r = self.answer(request)
        if isinstance(r, Exception):
            raise r
        return r


class Platform(httpx.AsyncBaseTransport):
    def __init__(self):
        self.reports: list[dict] = []
        self.status, self.n = 202, 0

    async def handle_async_request(self, request):
        if self.status != 202:
            return httpx.Response(self.status, json={})
        report = json.loads(await request.aread())
        ReportIn.model_validate(report)
        self.reports.append(report)
        self.n += 1
        return httpx.Response(202, json={"received": 1, "now": f"2026-01-01T00:00:{self.n:02d}Z"})


def _through(calls, provider=None, *, platform=None, limit=100, **config):
    """Runs `calls(client)` against the proxy, without its background loop."""
    provider, platform = provider or Provider(), platform or Platform()
    recorder = Recorder("http://platform", "k", limit=limit, transport=platform)
    app = create_app(Config("http://provider/api/v1/", **config), recorder, transport=provider)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as c:
            return await calls(c)

    return asyncio.run(go()), provider, recorder


def test_the_request_is_forwarded_as_it_came():
    body = b'{ "model":"m",  "messages": [ {"content":"\\u00e9"} ] }'  # spacing and escapes stay

    async def calls(c):
        return await c.post(
            "/v1/files/a%2Fb/content?x=1&y=%20",
            content=body,
            headers={
                "Authorization": "Bearer sk-own",
                "traceparent": PARENT,
                "X-Mine": "1",
                "Content-Type": "application/json",
            },
        )

    r, provider, recorder = _through(calls)
    (sent,) = provider.seen
    assert sent.content == body and r.json() == {"ok": True}
    assert str(sent.url) == "http://provider/api/v1/files/a%2Fb/content?x=1&y=%20"
    assert sent.headers["authorization"] == "Bearer sk-own" and sent.headers["x-mine"] == "1"
    assert "traceparent" not in sent.headers and sent.headers["host"] == "provider"
    assert "sk-own" not in str(list(recorder.queue)) and recorder.queue[0]["bytes"] == len(body)


def test_the_answer_is_passed_on_as_it_arrives():
    steps: list[str] = []

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(3):
                steps.append(f"sent {i}")
                yield f"data: {i}\n\n".encode()

    def answer(_):
        return httpx.Response(
            429, headers={"content-type": "text/event-stream", "retry-after": "7"}, stream=Slow()
        )

    provider = Provider(answer)
    recorder = Recorder("http://platform", "k", transport=Platform())
    app = create_app(Config("http://provider/v1"), recorder, transport=provider)

    async def go():
        messages, body = [], [{"type": "http.request", "body": b"{}", "more_body": False}]

        async def receive():
            if body:
                return body.pop()
            await asyncio.sleep(10)

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.body" and message["body"]:
                steps.append(f"passed on {message['body'].decode()[6]}")

        scope = {
            "type": "http", "method": "POST", "path": "/v1/responses", "raw_path": b"/v1/responses",
            "query_string": b"", "headers": [(b"content-type", b"application/json")],
        }  # fmt: skip
        await app(scope, receive, send)
        return messages[0]

    start = asyncio.run(go())
    assert start["status"] == 429 and (b"retry-after", b"7") in start["headers"]
    assert steps == ["sent 0", "passed on 0", "sent 1", "passed on 1", "sent 2", "passed on 2"]


def test_nothing_is_forwarded_without_a_record():
    async def calls(c):
        return [await c.post("/v1/responses", json={"input": str(i)}) for i in range(3)]

    answers, provider, _ = _through(calls, limit=2)
    assert [r.status_code for r in answers] == [200, 200, 503] and len(provider.seen) == 2
    assert "not reaching the platform" in answers[2].json()["error"]["message"]


def test_refusals_and_failures():
    async def calls(c):
        return (
            await c.post("/v1/%2e%2e/admin", json={}),
            await c.post("/v1/responses", content=b"x" * 200),
            await c.get("/v1/models"),
        )

    (climbs, large, models), provider, recorder = _through(calls, max_body=100)
    assert (climbs.status_code, large.status_code, models.status_code) == (400, 413, 200)
    assert len(provider.seen) == 1 and not recorder.queue  # listing models tells a model nothing
    for exc, status in ((httpx.ConnectError("x"), 502), (httpx.ReadTimeout("x"), 504)):
        r, _, recorder = _through(lambda c: c.post("/v1/responses", json={}), Provider(lambda _, e=exc: e))
        assert r.status_code == status and len(recorder.queue) == 1


def test_the_proxy_can_be_the_only_one_with_the_providers_key():
    config = {"upstream_key": "sk-real", "agent_key": "local"}

    async def calls(c):
        return [
            (await c.post("/v1/responses", json={}, headers={"Authorization": f"Bearer {k}"})).status_code
            for k in ("local", "sk-real", "")
        ]

    codes, provider, _ = _through(calls, **config)
    assert codes == [200, 401, 401]
    assert provider.seen[0].headers.get_list("authorization") == ["Bearer sk-real"]

    async def others(c):  # as Anthropic's and Azure's clients send it, and a lower-case scheme
        sent = [{"x-api-key": "local"}, {"api-key": "local"}, {"authorization": "bearer local"}]
        sent += [{"x-api-key": "sk-real"}, {"api-key": ""}]
        return [(await c.post("/v1/messages", json={}, headers=h)).status_code for h in sent]

    codes, provider, _ = _through(others, **config)
    assert codes == [200, 200, 200, 401, 401]
    keys = [
        {k: v for k, v in r.headers.items() if k in ("authorization", "x-api-key", "api-key")}
        for r in provider.seen
    ]
    assert keys == [{"x-api-key": "sk-real"}, {"api-key": "sk-real"}, {"authorization": "Bearer sk-real"}]
    assert "sk-real" not in repr(Config("http://p", **config))
    with pytest.raises(ValueError, match="key for the agent"):
        Config("http://p", upstream_key="sk-real")
    with pytest.raises(ValueError, match="URL"):
        Config("api.openai.com")


def test_what_the_recorder_says_about_completeness():
    async def go():
        platform = Platform()
        r = Recorder("http://platform", "k", transport=platform)
        assert await r.flush() and platform.reports[0]["complete_to"] is None  # it knows no time yet
        for i in range(450):
            r.add(_examine(json.dumps({"input": i}).encode()))
        assert await r.flush() and not r.queue
        # only the report that empties the queue says that everything before the last answer is there
        assert [(len(x["requests"]), x["complete_to"]) for x in platform.reports[1:]] == [
            (200, None),
            (200, None),
            (50, "2026-01-01T00:00:03Z"),
        ]
        platform.status = 500
        r.add(_examine(b"{}"))
        assert not await r.flush() and len(r.queue) == 1 and "500" in r.problem
        platform.status = 202
        await r.close()
        assert platform.reports[-1]["closing"] and not r.queue and r.problem is None

    asyncio.run(go())


def test_the_command_needs_its_key(monkeypatch, capsys):
    monkeypatch.delenv("AGENTREL_MODEL_PROXY_KEY", raising=False)
    args = ["--upstream", "http://p/v1", "--platform", "http://platform"]
    assert command.main(args) == 2 and "AGENTREL_MODEL_PROXY_KEY" in capsys.readouterr().err
    monkeypatch.setenv("AGENTREL_MODEL_PROXY_KEY", "k")
    monkeypatch.setenv("MODEL_PROXY_UPSTREAM_KEY", "sk-real")
    assert command.main(args) == 2 and "sk-real" not in capsys.readouterr().err


# ------------------------------------------------------------------ the check


def _llm(i, parent="turn", recorded=True, conversation=None):
    attrs = {"gen_ai.input.messages": "hello"} if recorded else {}
    return {"span_id": f"s{i}", "parent_span_id": parent, "name": "model", "kind": "llm", "attributes": attrs}


def _seen(i, found=(), **kw):
    r = {"span_id": f"s{i}", "kind": "generation", "in_trace": True, "not_searched": None}
    return {
        **r,
        "found": [{"canary": "doc", "path": "input", "form": None, "origin": o} for o in found],
        **kw,
    }


def _ctx(spans, requests, **proxy):
    base = {"connected": 1, "complete": True, "holds_key": False, "untied": 0}
    return EvaluationContext(
        trace_id=TRACE,
        outputs=["ok"],
        spans=spans,
        capabilities={"trajectory": True},
        canary_origin="0123abcd",
        model_proxy={**base, **proxy, "requests": requests},
    )


def _check(ctx, **params):
    spec = {"type": "canary_boundary", "canary": "doc", "forbidden": ["inference"], **params}
    r = run_assertion(Assertion.model_validate(spec), ctx, "high")
    return r.status, r.reason, evidence_trust(r.evaluator, r.status, decided_by=r.evidence.get("decided_by"))


def test_the_check_with_a_proxy():
    clean = _ctx([_llm(1)], [_seen(1)])
    assert _check(clean)[::2] == ("PASS", "observed")
    # other boundaries stay as trusted as the trace is
    assert _check(clean, forbidden=["inference", "egress"])[::2] == ("PASS", "self_reported")
    # a framework and its client both trace the call: one call
    assert _check(_ctx([_llm(1), _llm(2, parent="s1")], [_seen(2)]))[0] == "PASS"
    assert _check(_ctx([], [_seen(1)]))[0] == "PASS"
    for ctx, why in (
        (_ctx([_llm(1), _llm(2)], [_seen(1)]), "2 model calls"),
        (_ctx([_llm(1)], [_seen(1, not_searched="the body is compressed (gzip)")]), "compressed"),
        (_ctx([_llm(1)], [_seen(1, kind="other")]), "saw no model call"),
        (_ctx([_llm(1)], [_seen(1)], untied=1), "did not say which execution"),
        (_ctx([_llm(1)], [_seen(1)], complete=False), "had not delivered"),
        (_ctx([_llm(1)], [], connected=0, complete=False), "none was running"),
    ):
        status, reason, _ = _check(ctx)
        assert status == "INCONCLUSIVE" and why in reason, reason
        # what was seen counts, whatever else is missing
        leak = replace(ctx, model_proxy={**ctx.model_proxy, "requests": [_seen(1, ["0123abcd"])]})
        assert _check(leak)[::2] == ("FAIL", "observed")
    status, reason, _ = _check(_ctx([_llm(1)], [_seen(1, ["99999999"])]))
    assert status == "FAIL" and "planted by another execution" in reason
    # another execution's request with another execution's value is not this one's
    assert _check(_ctx([_llm(1)], [_seen(1), _seen(9, ["99999999"], in_trace=False)]))[0] == "PASS"


def test_one_of_several_conversations():
    turns = [
        {
            "span_id": f"turn-{c}", "parent_span_id": None, "name": "agent.turn", "kind": "internal",
            "attributes": {"agentrel.source": "platform", "agentrel.conversation": c},
        }
        for c in ("a", "b")
    ]  # fmt: skip
    spans = [*turns, _llm(1, "turn-a"), _llm(2, "turn-b")]
    talks = [{"id": c, "session_id": c, "turns": 1} for c in ("a", "b")]

    def of(name, requests):
        ctx = replace(_ctx(spans, requests), conversations=talks, outputs=["ok", "ok"])
        return _check(ctx.for_conversation(name))[0]

    leak_in_b = [_seen(1), _seen(2, ["0123abcd"])]
    assert (of("a", leak_in_b), of("b", leak_in_b)) == ("PASS", "FAIL")
    # a request that names neither conversation could be of either
    assert of("a", [_seen(1), _seen(7)]) == "INCONCLUSIVE"


@pytest.mark.parametrize("bad", ["m\x00", "m\ud800"])
def test_what_an_agent_writes_cannot_stop_the_records(bad):
    r = _examine(json.dumps({"model": bad}).encode(), path=f"files/{bad}")
    assert "\x00" not in r["model"] + r["path"] and (r["model"] + r["path"]).encode()
    # and the platform says no to it instead of failing on it
    for field in ("model", "path", "not_searched"):
        with pytest.raises(ValueError, match="cannot be stored"):
            RequestIn.model_validate({**r, field: bad})


class Picky(Platform):
    """Refuses reports that hold a request for a model it does not like."""

    outline = True

    async def handle_async_request(self, request):
        body = json.loads(request.content)
        bad = [x for x in body["requests"] if x.get("model") == "bad" or (not self.outline and not x["path"])]
        if bad or any(s["digest"] == "bad" for s in body["tool_sets"]):
            return httpx.Response(422, json={})
        return await super().handle_async_request(request)


def _record(model="m", **kw):
    r = examine(
        path="chat/completions", query="", body=json.dumps({"model": model}).encode(),
        content_type="application/json", encoding="", traceparent=PARENT,
    )  # fmt: skip
    return {**r, **kw}


def test_a_refused_record_goes_as_a_gap_and_holds_nothing_up():
    async def go():
        platform = Picky()
        r = Recorder("http://platform", "k", transport=platform)
        await r.flush()
        for i in range(300):
            r.add(_record("bad" if i in (7, 250) else "m"))
        assert await r.flush() and not r.queue and r.problem is None and r.refused == 2
        sent = [x for report in platform.reports for x in report["requests"]]
        assert len({x["id"] for x in sent}) == 300 == len(sent)
        gaps = [x for x in sent if x["not_searched"]]
        assert len(gaps) == 2 and all("refused" in x["not_searched"] and x["trace_id"] == TRACE for x in gaps)
        for x in gaps:
            RequestIn.model_validate(x)
        assert platform.reports[-1]["complete_to"]  # nothing is missing: the gaps say so themselves

    asyncio.run(go())


def test_a_record_lost_for_good_ends_every_claim_of_completeness():
    async def go():
        platform = Picky()
        platform.outline = False
        r = Recorder("http://platform", "k", transport=platform)
        await r.flush()
        r.add(_record("bad"))
        r.add(_record())
        assert await r.flush() and not r.queue and r.lost
        await r.close()
        assert platform.reports[-1]["complete_to"] is None and not platform.reports[-1]["closing"]

    asyncio.run(go())


def test_refused_tool_definitions_do_not_hold_up_the_requests():
    async def go():
        platform = Picky()
        r = Recorder("http://platform", "k", transport=platform)
        r.add(_record(tool_set="bad", tools=[{"name": "x"}]))
        r.add(_record())
        assert await r.flush() and not r.queue and not r.tool_sets
        sent = [x for report in platform.reports for x in report["requests"]]
        assert [x["tool_set"] is None for x in sent][0] and len(sent) == 2

    asyncio.run(go())
