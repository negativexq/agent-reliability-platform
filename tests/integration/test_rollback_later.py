# ruff: noqa: F811 - pytest fixtures imported from the release tests
"""A version that has worked and stops working is rolled back by itself where the environment says so
(ADR-0047), and never where going back is known not to help."""

from datetime import datetime, timedelta

import pytest
from agentrel_api.core.db import session_scope, utcnow
from agentrel_api.models import Deployment
from agentrel_api.modules.deployments import service
from agentrel_api.modules.deployments.adapters.base import DeployError
from agentrel_api.workers.queue import ClaimedJob
from agentrel_cli.client import ApiError
from sqlalchemy import select

from tests.integration.test_phase5_release import DIGESTS, _deploy, _setup, deploy_env  # noqa: F401
from tests.support.deploy import FakeDockerAdapter

pytestmark = pytest.mark.integration
ENV = "/environments/development"


@pytest.fixture
def serving(api, worker, deploy_env, monkeypatch):
    """5.0.0, then 5.1.0, then 5.1.1, all healthy; 5.1.1 serves."""
    _setup(api, monkeypatch)
    ids = {}
    for v in DIGESTS:
        dep = _deploy(
            api, worker, "development", agent_version_id=api.agent_version("customer-service", v)["id"]
        )
        assert dep["status"] == "HEALTHY"
        ids[v] = dep["id"]
    return ids


@pytest.fixture
def look(api, worker):
    """Looks `times` at what serves, the first `minutes` before now."""

    def _look(times=1, minutes=0):
        for _ in range(times):
            active = api.get(ENV)["active"]["id"]
            job = ClaimedJob(
                active, "deployment.health", {"deployment_id": active, "periodic": True}, 1, 3, "w"
            )
            service.handle_health(job)
            worker.drain()
            with session_scope() as db:
                dep = db.get(Deployment, active)
                if minutes and (sick := (dep.details or {}).get("unhealthy")):
                    since = min(sick["since"], (utcnow() - timedelta(minutes=minutes)).isoformat())
                    dep.details = {**dep.details, "unhealthy": {**sick, "since": since}}
        return api.get(ENV)["active"]

    return _look


def _after(api, minutes):
    return api.request("PATCH", ENV, json={"rollback_after_minutes": minutes})["rollback_after_minutes"]


def _version(dep):
    return dep["agent_version"]["version"]


def test_only_an_admin_decides_it_and_it_is_off_by_default(api, reviewer_api, serving):
    assert api.get(ENV)["rollback_after_minutes"] == 0
    for bad in (-1, 1441):
        with pytest.raises(ApiError, match="422"):
            _after(api, bad)
    with pytest.raises(ApiError, match="403"):
        _after(reviewer_api, 30)
    assert _after(api, 30) == 30 and _after(api, 0) == 0
    changes = [e["data"] for e in api.get("/audit-events?action=environment.update")["items"]]
    assert changes[-1]["after"] == {"rollback_after_minutes": 30}


def test_nothing_is_rolled_back_unless_asked(api, serving, look):
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    dep = look(5, minutes=600)
    assert _version(dep) == "5.1.1" and dep["status"] == "UNHEALTHY"


def test_it_goes_back_after_the_time_and_three_looks(api, serving, look, monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_HOOK", "x" * 32)
    hook = {"slug": "ops", "name": "Ops", "kind": "webhook", "config": {"url": "http://127.0.0.1:9/hook"}}
    channel = api.post("/alert-channels", hook)["id"]
    events = ["deployment.unhealthy", "deployment.rolled_back"]
    api.post("/alert-rules", {"slug": "sick", "name": "Sick", "channel_id": channel, "events": events})
    _after(api, 30)
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    assert _version(look(4)) == "5.1.1"  # looked often enough, not for long enough

    FakeDockerAdapter.unhealthy = set()
    assert look()["status"] == "HEALTHY"  # it came back, so the time starts over
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    assert _version(look(2, minutes=31)) == "5.1.1"  # long enough, but looked at twice only

    now = look()
    assert _version(now) == "5.1.0" and now["status"] == "HEALTHY" and now["kind"] == "rollback"
    old = api.get(f"/deployments/{serving['5.1.1']}")
    assert old["status"] == "ROLLED_BACK" and old["events"][-2]["actor"] == "system"
    assert "automatic rollback: unhealthy for 31 minutes" in old["events"][-2]["reason"]
    sent = [d for d in api.get("/alert-deliveries")["items"] if d["event_type"] == "deployment.rolled_back"]
    assert len(sent) == 1 and sent[0]["resource_id"] == serving["5.1.1"]


def test_an_outage_of_what_every_version_needs_goes_back_once(api, serving, look):
    _after(api, 30)
    FakeDockerAdapter.unhealthy = set(DIGESTS.values())
    look(3, minutes=31)
    assert _version(look(4, minutes=31)) == "5.1.0"  # and not on to 5.0.0

    # nor later, when it has worked in between
    FakeDockerAdapter.unhealthy = set()
    assert look()["status"] == "HEALTHY"
    FakeDockerAdapter.unhealthy = set(DIGESTS.values())
    dep = look(5, minutes=31)
    assert _version(dep) == "5.1.0" and dep["status"] == "UNHEALTHY"
    reasons = [e["reason"] for e in api.get(f"/deployments/{dep['id']}")["events"]]
    assert sum("brought this version back" in r for r in reasons) == 1


def test_a_rollback_somebody_asked_for_can_be_followed_by_one(api, worker, serving, look):
    _after(api, 30)
    api.post(f"/deployments/{serving['5.1.1']}/rollback", {"reason": "customers complain"})
    worker.drain()
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.0"]}
    assert _version(look(4, minutes=31)) == "5.0.0"


def test_a_container_somebody_replaced_is_left_alone(api, serving, look):
    _after(api, 30)
    name = next(n for n, d in FakeDockerAdapter.serving.items() if d == DIGESTS["5.1.1"])
    FakeDockerAdapter.serving[name] = "sha256:" + "f" * 64
    assert _version(look(5, minutes=60)) == "5.1.1"


def test_not_being_able_to_look_is_no_reason_to_go_back(api, serving, look):
    """The targets file changed since: nobody knows how the version does, and it may serve well."""
    from pathlib import Path

    from agentrel_api.core.config import get_settings

    _after(api, 30)
    targets = Path(get_settings().deploy_targets_file)
    before = targets.read_text()
    targets.write_text(before.replace("host_port: 18111", "host_port: 18112"))
    assert targets.read_text() != before
    dep = look(5, minutes=60)
    assert _version(dep) == "5.1.1" and dep["status"] == "UNHEALTHY"
    # what was seen before does count, once somebody can look again
    targets.write_text(before)
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    assert _version(look(2, minutes=60)) == "5.1.1"
    assert _version(look(1)) == "5.1.0"


def test_a_failed_rollback_is_not_tried_again_in_the_same_outage(api, serving, look):
    _after(api, 30)
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    FakeDockerAdapter.images.discard(DIGESTS["5.1.0"])  # the older image is gone from the machine
    dep = look(6, minutes=60)
    assert _version(dep) == "5.1.1" and dep["status"] == "UNHEALTHY"
    with session_scope() as db:
        tried = db.scalars(select(Deployment).where(Deployment.kind == "rollback")).all()
        assert [d.status for d in tried] == ["FAILED"]


def test_a_deployment_on_its_way_is_not_crossed(api, worker, serving, look):
    """Somebody already deploys the repair: the platform waits, and does not count it as its try."""
    _after(api, 30)
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    look(2, minutes=60)
    v = api.agent_version("customer-service", "5.0.0")["id"]
    api.post("/deployments", {"environment": "development", "agent_version_id": v})
    with session_scope() as db:
        dep = db.get(Deployment, serving["5.1.1"])
        service._apply_health(db, dep, "unhealthy", {"reason": "503"}, post_deploy=False)
        assert dep.status == "UNHEALTHY" and not dep.details["unhealthy"].get("tried")
        assert datetime.fromisoformat(dep.details["unhealthy"]["since"]) < utcnow() - timedelta(minutes=59)
    worker.drain()
    assert _version(api.get(ENV)["active"]) == "5.0.0"


def test_a_container_somebody_stopped_is_left_alone(api, serving, look):
    _after(api, 30)
    FakeDockerAdapter.unhealthy = {DIGESTS["5.1.1"]}
    FakeDockerAdapter.seen = {"stopped": True}
    dep = look(5, minutes=60)
    assert _version(dep) == "5.1.1" and dep["status"] == "UNHEALTHY"


def test_an_engine_that_does_not_answer_says_nothing_about_the_version(api, serving, worker):
    _after(api, 30)
    active = api.get(ENV)["active"]["id"]
    FakeDockerAdapter.silent = True
    what = {"deployment_id": active, "periodic": True}
    job = ClaimedJob(active, "deployment.health", what, 3, 3, "w")
    with pytest.raises(DeployError) as e:
        service.handle_health(job)
    service.on_health_exhausted(job, str(e.value))
    dep = api.get(f"/deployments/{active}")
    assert dep["status"] == "UNHEALTHY" and "did not answer" in dep["events"][-1]["reason"]
    assert "unhealthy" not in dep["details"]  # no time runs against the version
    FakeDockerAdapter.silent = False
    service.handle_health(job)
    assert api.get(f"/deployments/{active}")["status"] == "HEALTHY"


def test_a_container_that_keeps_ending_is_said_although_it_answers(api, serving, look):
    def said(dep):
        return [e["reason"] for e in api.get(f"/deployments/{dep['id']}")["events"] if "ended" in e["reason"]]

    for restarts, events in ((0, 0), (1, 1), (1, 1), (3, 2), (0, 2), (1, 3)):  # 0 again: started by hand
        FakeDockerAdapter.seen = {"restarts": restarts}
        assert len(said(look())) == events, restarts
    assert said(look())[0].endswith("again once since the last look")
