"""Accepted work that is followed by the number the tool gave it (`reconcile.args_from_answer`, ADR-0051)."""

import json

import httpx
import pytest
import yaml
from agentrel_gateway.config import ConfigError
from agentrel_gateway.service import _id_of

from tests.unit.test_gateway import CONFIG, call, chain_ok, run
from tests.unit.test_gateway_accepted import NOTHING, tomorrow
from tests.unit.test_gateway_already_done import lose_the_answer
from tests.unit.test_gateway_answers import PAY, Payouts, payouts, said
from tests.unit.test_gateway_mcp import env, headers, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import FRESH, elsewhere, last, refund, start

JOB = {
    "tool": "get_job",
    "args_from_answer": {"job_id": "job.id"},
    "found": "id",
    "status": {"field": "status", "done": ["done"], "failed": ["failed"]},
}


def with_job(path: str = "/jobs/{job_id}", query: dict | None = None, **reconcile) -> dict:
    tools = yaml.safe_load(CONFIG.read_text())["tools"]
    tools["get_job"] = {"upstream": "backend", "path": path, "query": query or {}}
    tools["execute_refund"]["reconcile"] = {**JOB, **reconcile}
    return tools


class Jobs:
    """Takes a refund as a job. It is asked by its number only, and knows some other customer's jobs too."""

    def __init__(self, gw, answer: httpx.Response):
        self.jobs = {"job-1": "running", "someone-elses": "done"}
        self.page: httpx.Response | None = None  # a status page that has no state in it
        self.asked: list[str] = []
        inner, me = gw.upstream_transport.inner, self

        class Wire(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                if request.url.path == "/tools/refunds":
                    return httpx.Response(answer.status_code, content=answer.content, headers=answer.headers)
                if not request.url.path.startswith(("/jobs", "/tenants")):
                    return await inner.handle_async_request(request)
                me.asked.append(request.url.raw_path.decode())
                if me.page is not None:
                    return httpx.Response(
                        me.page.status_code, content=me.page.content, headers=me.page.headers
                    )
                n = request.url.path.rsplit("/", 1)[1]
                if n not in me.jobs:
                    return httpx.Response(404, json={"error": "no such job"})
                return httpx.Response(200, json={"id": n, "status": me.jobs[n]})

        gw.upstream_transport.inner = Wire()


def took(body: object = None, status: int = 202, **header: str) -> httpx.Response:
    return httpx.Response(status, json=body if body is not None else {}, headers=header)


async def job(env, sid: str, answer: httpx.Response, tools=None, **kw):  # noqa: F811
    gw, _ = make(env, tools=tools or with_job(), **kw)
    await start(gw, sid)
    jobs = Jobs(gw, answer)
    return gw, jobs, await call(gw, sid, "execute_refund", refund())


# ------------------------------------------------------------------ followed by its number


@pytest.mark.parametrize(("ends", "outcome"), [("done", "committed"), ("failed", "not_committed")])
@run
async def test_work_is_followed_by_the_number_the_tool_gave_it(env, monkeypatch, ends, outcome):  # noqa: F811
    gw, jobs, a = await job(env, "job-a", took({"job": {"id": "job-1"}}))
    assert a.status == 202 and json.loads(a.body) == {"job": {"id": "job-1"}}
    first = last(gw)
    assert gw.unresolved.all()[0]["args"] == {"job_id": "job-1"}
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    jobs.jobs["job-1"] = ends
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, outcome: 1}
    assert last(gw)["reconciles"] == first["receipt_id"] and jobs.asked == ["/jobs/job-1"] * 2
    chain_ok(gw)


@pytest.mark.parametrize(
    "where",
    [
        "/jobs/job-1",
        "/jobs/job-1/",
        "https://api.example.com/jobs/job-1",
        "https://api.example.com/public/v2/jobs/job-1?api-version=3&t=secret#x",
        "/jobs/job%2D1",
    ],
)
@run
async def test_the_number_is_taken_from_the_address_in_a_header(env, where):  # noqa: F811
    """The address itself is not used: whoever writes the answer does not choose where the gateway goes."""
    tools = with_job(args_from_answer={"job_id": "header:Operation-Location"})
    gw, jobs, a = await job(env, "job-b", took(**{"operation-location": where}), tools)
    jobs.jobs["job-1"] = "done"
    assert await gw.reconcile() == {**NOTHING, "committed": 1} and jobs.asked == ["/jobs/job-1"]
    assert "operation-location" not in a.headers


@run
async def test_the_number_and_an_argument_of_the_call_go_together(env):  # noqa: F811
    tools = with_job("/tenants/{shop}/jobs/{job_id}", args={"shop": "order_id"})
    gw, jobs, _ = await job(env, "job-c", took({"job": {"id": "job-1"}}), tools)
    jobs.jobs["job-1"] = "done"
    assert await gw.reconcile() == {**NOTHING, "committed": 1}
    assert jobs.asked == ["/tenants/ORD-100/jobs/job-1"]


@run
async def test_the_number_is_still_known_after_a_restart(env):  # noqa: F811
    gw, jobs, _ = await job(env, "job-d", took({"job": {"id": "job-1"}}))
    gw.spool._held.close()
    again, _ = make(env, tools=with_job())
    jobs = Jobs(again, took())
    jobs.jobs["job-1"] = "done"
    assert await again.reconcile() == {**NOTHING, "committed": 1}


@pytest.mark.parametrize(("state", "outcome"), [("paid", "committed"), ("lost", "not_committed")])
@run
async def test_an_mcp_tool_gives_the_number_in_its_result(env, state, outcome):  # noqa: F811
    class Later(Payouts):
        def serve(self, request, call):
            params = json.loads(request.content)["params"]
            if params["name"] == "pay_out":
                out = {"task": 7, "state": "queued"}
            else:
                self.finds.append(params["arguments"])
                out = {"task": 7, "state": state}
            return said(200, {"result": {"resultType": "complete", "content": [], "structuredContent": out}})(
                request, call
            )

    lookup = {
        "args": {},
        "args_from_answer": {"id": "task"},
        "found": "task",
        "status": {"field": "state", "done": ["paid"], "failed": ["lost"]},
    }
    gw, server = payouts(env, lookup=lookup, answer={"field": "state", "done": ["paid"]})
    server.answer = Later.serve.__get__(server)
    a = await gw.call("pay_out", PAY, headers("pay"))  # looked up before the agent hears
    assert a.status == 200 and json.loads(a.body)["isError"] is (outcome == "not_committed")
    assert last(gw)["outcome"] == outcome and server.finds == [{"id": "7"}]


# ------------------------------------------------------------------ no number, or none that can be used


@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        "job-1",
        {"job": None},
        {"job": "job-1"},
        {"job": [{"id": "job-1"}, {"id": "someone-elses"}]},
        {"job": {"id": None}},
        {"job": {"id": ""}},
        {"job": {"id": "  "}},
        {"job": {"id": True}},
        {"job": {"id": {"x": 1}}},
        {"job": {"id": ["job-1"]}},
        {"job": {"id": "x" * 513}},
        {"job": {"id": "job-1\r\nX-Evil: 1"}},
        {"job": {"id": "https://api.example.com/users/someone-elses"}},
        {"job": {"id": "https://[broken/jobs/1"}},
    ],
)
@run
async def test_without_a_usable_number_nothing_is_looked_up_and_the_call_stays_open(env, caplog, body):  # noqa: F811
    gw, jobs, a = await job(env, "job-e", took(body))
    assert a.status == 202  # the agent's answer does not depend on it
    receipt = last(gw)
    assert receipt["upstream"]["unknown"] is True and receipt["upstream"]["status"] == 202
    assert gw.health()["unresolved"] == 0 and await gw.reconcile() == NOTHING and jobs.asked == []
    assert "no usable 'job.id'" in caplog.text
    chain_ok(gw)


@pytest.mark.parametrize("odd", ["..", ".", "../users/1", "a/../../users/1", "1?all=true", "1#x", "%2e%2e"])
@run
async def test_a_number_cannot_lead_the_gateway_to_another_address(env, odd):  # noqa: F811
    gw, jobs, _ = await job(env, "job-f", took({"job": {"id": odd}}))
    assert await gw.reconcile() == {**NOTHING, "undecided": 1}
    assert all(p.startswith("/jobs/") and p.count("/") == 2 and "?" not in p for p in jobs.asked)


@run
async def test_a_lost_answer_had_the_number_in_it(env, caplog):  # noqa: F811
    """Nobody but a person can ask then, and nothing is guessed."""
    gw, _ = make(env, tools=with_job())
    await start(gw, "job-g")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "job-g", "execute_refund", refund())).status == 504
    assert last(gw)["upstream"]["unknown"] is True
    assert gw.health()["unresolved"] == 0 and await gw.reconcile() == NOTHING


@run
async def test_a_stop_before_the_answer_leaves_nothing_to_ask_by(env):  # noqa: F811
    gw, _ = make(env, tools=with_job())
    await start(gw, "job-h")

    async def die(*_, **__):
        raise SystemExit("killed")

    gw._call_route = die
    with pytest.raises(SystemExit):
        await call(gw, "job-h", "execute_refund", refund())
    gw.spool._held.close()
    again, _ = make(env, tools=with_job())
    assert again.recovered == 1 and again.health()["unresolved"] == 0
    chain_ok(again)


@run
async def test_a_call_that_was_done_at_once_is_not_followed(env, caplog):  # noqa: F811
    gw, jobs, _ = await job(env, "job-i", took({"id": "RF-1"}, status=200))
    assert "unknown" not in last(gw)["upstream"] or not last(gw)["upstream"]["unknown"]
    assert gw.health()["unresolved"] == 0 and "no usable" not in caplog.text


@run
async def test_a_call_listed_under_another_configuration_is_not_asked_without_its_number(env):  # noqa: F811
    """Or a query without a value would find what others did."""
    gw, jobs, _ = await job(env, "job-j", took({"job": {"id": "job-1"}}))
    gw.spool._held.close()
    renamed = with_job("/jobs", {"job": "number"}, args_from_answer={"number": "job.id"})
    again, _ = make(env, tools=renamed)
    jobs = Jobs(again, took())
    assert await again.reconcile() == {**NOTHING, "undecided": 1} and jobs.asked == []


@run
async def test_the_number_does_not_get_into_the_receipt(env):  # noqa: F811
    gw, _, _ = await job(env, "job-k", took({"job": {"id": "job-1"}}))
    assert "job-1" not in json.dumps(last(gw))


@run
async def test_a_failure_inside_the_gateway_leaves_nothing_to_ask_by(env):  # noqa: F811
    gw, _ = make(env, tools=with_job())
    await start(gw, "job-l")

    async def broken(*_, **__):
        raise RuntimeError("a bug")

    gw._call_route = broken
    assert (await call(gw, "job-l", "execute_refund", refund())).status == 502
    assert last(gw)["upstream"]["unknown"] is True and gw.health()["unresolved"] == 0


@run
async def test_an_answer_too_large_to_read_still_has_its_headers(env):  # noqa: F811
    tools = with_job(args_from_answer={"job_id": "header:location"})
    gw, _ = make(env, tools=tools, max_response_bytes=1024)
    await start(gw, "job-m")
    jobs = Jobs(gw, took("x" * 5000, location="/jobs/job-1"))
    assert (await call(gw, "job-m", "execute_refund", refund())).status == 502
    jobs.jobs["job-1"] = "done"
    assert await gw.reconcile() == {**NOTHING, "committed": 1}


@run
async def test_a_retry_that_is_refused_hears_that_the_first_may_have_been_carried_out(env):  # noqa: F811
    """Before a call there is no number to ask by. That is not looked up, and not said to be a lookup."""
    gw, jobs, _ = await job(env, "job-n", took({"job": {"id": "job-1"}}), facts=FRESH)
    await elsewhere("job-n")
    a = await call(gw, "job-n", "execute_refund", refund())
    assert a.status == 403 and "may have been carried out" in json.loads(a.body)["error"]["reason"]
    read = [f["tool"] for f in last(gw).get("facts_read", [])]
    assert "get_job" not in read and jobs.asked == []


def test_a_lookup_that_takes_all_arguments_in_its_body_is_fine(env):  # noqa: F811
    tools = with_job("/jobs/search")
    tools["get_job"] |= {"method": "POST", "body": "arguments"}
    make(env, tools=tools)


# ------------------------------------------------------------------ a status page that only has a code


def with_codes(**codes) -> dict:
    tools = with_job()
    by = tools["execute_refund"]["reconcile"]
    del by["found"], by["status"]
    by["status_code"] = {"done": [200, 303], "failed": [422], **codes}
    return tools


@pytest.mark.parametrize(
    ("page", "outcome"),
    [
        (httpx.Response(202, json={"status": "done"}), None),  # what it says beside the code is not read
        (httpx.Response(200, text="<html>your export</html>"), "committed"),
        (httpx.Response(200), "committed"),
        (httpx.Response(200, text="x" * 5000), "committed"),  # the result itself, larger than what is read
        (httpx.Response(303, headers={"location": "http://169.254.169.254/x"}), "committed"),
        (httpx.Response(422, json={}), "not_committed"),
        (httpx.Response(302, headers={"location": "/login"}), None),
        (httpx.Response(204), None),
        *((httpx.Response(c), None) for c in (400, 401, 403, 404, 410, 429, 500, 503)),
    ],
    ids=lambda x: str(x.status_code) if isinstance(x, httpx.Response) else None,
)
@run
async def test_the_code_of_a_status_page_says_what_became_of_it(env, monkeypatch, page, outcome):  # noqa: F811
    gw, _ = make(env, tools=with_codes(), max_response_bytes=1024)
    await start(gw, "job-o")
    jobs = Jobs(gw, took({"job": {"id": "job-1"}}))
    assert (await call(gw, "job-o", "execute_refund", refund())).status == 202
    jobs.page = page
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, outcome or "undecided": 1}
    assert jobs.asked == ["/jobs/job-1"]  # a redirect is an answer, and not followed
    if outcome:
        assert last(gw)["lookup"]["status"] == page.status_code
    chain_ok(gw)


@pytest.mark.parametrize(("code", "outcome"), [(303, "committed"), (404, "not_committed"), (202, None)])
@run
async def test_after_a_lost_answer_a_page_that_is_not_there_is_a_no(env, monkeypatch, code, outcome):  # noqa: F811
    """Asked by the call's own argument. For accepted work the same 404 decides nothing."""
    tools = with_codes()
    tools["execute_refund"]["reconcile"] |= {"args": {"job_id": "idempotency_key"}, "args_from_answer": {}}
    gw, _ = make(env, tools=tools)
    await start(gw, "job-p")
    lose_the_answer(gw, happens=True)
    assert (await call(gw, "job-p", "execute_refund", refund())).status == 504
    jobs = Jobs(gw, took())
    jobs.page = httpx.Response(code)
    tomorrow(monkeypatch)
    assert await gw.reconcile() == {**NOTHING, outcome or "undecided": 1}


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"found": "id"}, "give `found`"),
        ({"status": JOB["status"]}, "give `found`"),
        ({"status_code": None}, "give `found`"),
        ({"status_code": {"done": []}}, "at least 1 item"),
        ({"status_code": {"done": [202]}}, "Input should be"),
        ({"status_code": {"done": [200], "failed": [404]}}, "Input should be"),
        ({"status_code": {"done": [200], "failed": [500]}}, "Input should be"),
    ],
)
def test_codes_that_would_decide_wrongly_are_refused(env, change, why):  # noqa: F811
    tools = with_codes()
    tools["execute_refund"]["reconcile"] |= change
    with pytest.raises(ConfigError, match=why):
        make(env, tools=tools)


def test_an_mcp_tool_has_no_status_code(env):  # noqa: F811
    lookup = {"found": "", "status_code": {"done": [200]}}
    with pytest.raises(ConfigError, match="has no `status_code`"):
        payouts(env, lookup=lookup)


# ------------------------------------------------------------------ the id in what was given


@pytest.mark.parametrize(
    ("value", "path", "found"),
    [
        ("job-1", "/jobs/{id}", "job-1"),
        (42, "/jobs/{id}", "42"),
        ("operations/42", "/v1/{id}", "operations/42"),  # an id with a slash, not an address
        ("/jobs/9/status", "/jobs/{id}/status", "9"),
        ("https://a/t/7/jobs/9", "/t/{shop}/jobs/{id}", "9"),
        ("https://a/t/7/jobs/9", "/t/{id}/jobs/{n}", "7"),
        ("/jobs/9/status", "/jobs/{id}", None),  # another address than the lookup's
        ("/users/9", "/jobs/{id}", None),
        ("/myjobs/9", "/jobs/{id}", None),
        ("/jobsX9", "/jobs.{id}", None),  # a dot is a dot
        ("https://a/any/9", "/jobs", "9"),  # the lookup has it in its query: the last part
        ("https://a/any/9", "", "9"),  # an MCP tool
        ("https://a/any/a%2Fb", "", "a/b"),
        ("https://a", "", None),
        ("/", "", None),
        ("/jobs/%00", "/jobs/{id}", None),
        ("/jobs/", "/jobs/{id}", None),
    ],
)
def test_the_id_in_what_an_answer_gave(value, path, found):
    assert _id_of(value, path, "id") == found


# ------------------------------------------------------------------ the configuration


@pytest.mark.parametrize(
    ("tools", "why"),
    [
        (with_job(args_from_answer={}), "say with `args` or `args_from_answer`"),
        (with_job(args={"job_id": "order_id"}), "in `args` and in `args_from_answer`"),
        (with_job(status=None), "needs `status`"),
        (with_job(args_from_answer={"job_id": ""}), "names a field"),
        (with_job(args_from_answer={"job_id": "header: "}), "names a field"),
        (with_job(args_from_answer={"jobid": "job.id"}), "takes \\['job_id'\\]"),
        (with_job("/jobs", {"job": "job_id"}, args_from_answer={"jobid": "job.id"}), "takes \\['job_id'\\]"),
        (with_job("/tenants/{shop}/jobs/{job_id}"), "takes \\['job_id', 'shop'\\]"),
        (with_job(args={"shop": "order_id"}), "takes \\['job_id'\\]"),
    ],
)
def test_a_lookup_that_would_not_ask_for_this_work_is_refused_at_the_start(env, tools, why):  # noqa: F811
    with pytest.raises(ConfigError, match=why):
        make(env, tools=tools)


def test_an_mcp_tools_answer_has_no_headers(env):  # noqa: F811
    lookup = {
        "args": {},
        "args_from_answer": {"id": "header:location"},
        "status": {"field": "state", "done": ["paid"]},
    }
    with pytest.raises(ConfigError, match="an MCP tool has no 'header:location'"):
        payouts(env, lookup=lookup)
