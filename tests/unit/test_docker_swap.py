"""What is left on the engine when a local Docker deployment goes wrong: the container that served
before serves again, and is never removed before another one runs in its place."""

import dataclasses
import subprocess

import pytest
from agentrel_api.modules.deployments.adapters import docker_local
from agentrel_api.modules.deployments.adapters.base import DeployError
from agentrel_api.modules.deployments.targets import Isolation, snapshot

from tests.unit.test_phase5_units import _req

NAME, PREV = "agentrel-cs-test", "agentrel-cs-test-prev"
PORT = "agentrel-cs-test-port"


class Engine:
    """Containers by name. `run` and `stop` can be told to refuse, or to give no answer in time."""

    def __init__(self, **how):
        self.box = {NAME: {"Id": "old", "State": {"Running": True}}}
        self.how, self.late, self.nets = how, None, []

    def __call__(self, args, env=None):
        verb, name = args[0], args[-1]
        ok = lambda out="", code=0: subprocess.CompletedProcess(args, code, out, "port in use")  # noqa: E731
        if verb == "stop":
            self.box[name]["State"]["Running"] = False
        elif verb == "start":
            if name not in self.box or self.how.get("start") == "refused":
                return ok(code=1)
            self.box[name]["State"]["Running"] = True
        elif verb == "rename":
            _, was, now = args
            if self.late:  # the engine finishes, only now, what nobody waited for
                self.box[NAME], self.late = self.late, None
            if now in self.box or was not in self.box:
                return ok(code=1)
            self.box[now] = self.box.pop(was)
        elif verb == "rm":
            self.box.pop(name, None)
        elif verb == "network":
            self.nets.append((args[-2], name))
        elif verb == "create":
            name = args[args.index("--name") + 1]
            if self.how.get("create") == "refused":
                return ok(code=1)
            self.box[name] = {"Id": "new port", "State": {"Running": False}}
        elif verb == "run":
            label = args[args.index("--label") + 1].partition("=")[2]
            new = {"Id": "new", "State": {"Running": True}}
            new["Config"] = {"Labels": {docker_local.LABEL_DEPLOYMENT: label}}
            how = self.how.get("run")
            if how == "refused":
                self.box[NAME] = new | {"State": {"Running": False}}
                return ok(code=125)
            if how == "slow, runs":
                self.box[NAME] = new
            if how == "slow, created late":
                self.late = new | {"State": {"Running": False}}
            if how:
                raise DeployError("docker run timed out")
            self.box[NAME] = new
            return ok("new\n")
        if self.how.get(verb) == "slow":
            raise DeployError(f"docker {verb} timed out")
        return ok()

    def serves(self):
        return {n: c["Id"] for n, c in self.box.items() if c["State"]["Running"]}


@pytest.fixture
def swap(monkeypatch):
    monkeypatch.setenv("AGENTREL_SECRET_UNIT_TEST_GATEWAY_KEY", "s3cr3t-value")
    monkeypatch.setattr(docker_local.time, "sleep", lambda _: None)

    def make(engine):
        a = docker_local.DockerLocalAdapter(binary="none")
        monkeypatch.setattr(a, "_docker", engine)
        monkeypatch.setattr(a, "_inspect", lambda kind, ref: engine.box.get(ref))
        monkeypatch.setattr(a, "verify_artifact", lambda req: {})
        return a

    return make


def test_a_swap_that_works_leaves_the_new_container_only(swap):
    engine = Engine()
    out = swap(engine).deploy(_req())
    assert out.details["container_id"] == "new" and out.details["replaced_previous_container"]
    assert engine.serves() == {NAME: "new"} and PREV not in engine.box


@pytest.mark.parametrize("how", ["refused", "slow, nothing there", "slow, created late"])
def test_the_old_container_serves_again_when_the_new_one_does_not_start(swap, how):
    engine = Engine(run=how)
    for _ in range(2):  # the second try must not remove the only one that works
        with pytest.raises(DeployError, match="docker run"):
            swap(engine).deploy(_req())
        assert engine.serves() == {NAME: "old"} and list(engine.box) == [NAME]


def test_a_slow_run_whose_container_runs_is_a_deployment(swap):
    engine = Engine(run="slow, runs")
    out = swap(engine).deploy(_req())
    assert out.details["container_id"] == "new" and engine.serves() == {NAME: "new"}


@pytest.mark.parametrize("verb", ["stop", "rename"])
def test_an_old_container_that_is_slow_to_stop_or_move_serves_again(swap, verb):
    engine = Engine(**{verb: "slow"})
    with pytest.raises(DeployError, match=f"docker {verb} timed out"):
        swap(engine).deploy(_req())
    assert "old" in engine.serves().values() or verb == "rename"
    engine.how = {}
    swap(engine).deploy(_req())  # and whatever was left, the next one works
    assert engine.serves() == {NAME: "new"} and list(engine.box) == [NAME]


def test_a_new_container_serves_although_the_old_one_could_not_be_removed(swap):
    engine = Engine(rm="slow")
    assert swap(engine).deploy(_req()).details["container_id"] == "new"
    assert engine.serves() == {NAME: "new"}


def test_a_swap_cut_off_by_a_lost_worker_is_finished_by_the_next(swap):
    engine = Engine(run="refused")
    engine.box = {PREV: {"Id": "old", "State": {"Running": False}}}
    with pytest.raises(DeployError, match="port in use"):
        swap(engine).deploy(_req())
    assert engine.serves() == {NAME: "old"}


def test_an_old_container_that_does_not_come_back_is_said_so(swap):
    with pytest.raises(DeployError, match="timed out; the previous container could not be started again"):
        swap(Engine(run="slow", start="refused")).deploy(_req())


# ------------------------------------------------------------------ an agent that reaches only the gateway


def isolated(**more):
    req = _req()
    target = req.target.model_copy(update={"isolation": Isolation(network="cs-agents", **more)})
    return dataclasses.replace(req, target=target)


def with_ports(**how):
    engine = Engine(**how)
    engine.box["cs-agents"] = {"Id": "net", "Internal": True, "State": {"Running": False}}
    return engine


def test_an_isolated_agent_publishes_nothing_and_its_port_is_forwarded(swap):
    engine = with_ports()
    swap(engine).deploy(isolated())
    assert engine.serves() == {NAME: "new", PORT: "new port"} and engine.nets == [("cs-agents", PORT)]
    req = isolated()
    agent, port = docker_local.run_args(req, req.target), docker_local.port_args(req, req.target)
    assert "--publish" not in agent and agent[agent.index("--network") + 1] == "cs-agents"
    assert port[port.index("--publish") + 1] == f"127.0.0.1:{req.target.host_port}:8100"
    assert port[-1] == f"{NAME}:8100" and port[port.index("--pull") + 1] == "never"


@pytest.mark.parametrize("before", ["isolated", "published"])
def test_a_port_that_does_not_open_brings_back_what_served(swap, before):
    engine = with_ports(create="refused")
    if before == "isolated":
        engine.box[PORT] = {"Id": "old port", "State": {"Running": True}}
    served = engine.serves()
    with pytest.raises(DeployError, match="port cannot be opened"):
        swap(engine).deploy(isolated())
    assert engine.serves() == served and set(engine.box) == {*served, "cs-agents"}


def test_the_port_of_an_isolated_agent_goes_when_the_next_one_publishes_its_own(swap):
    engine = with_ports()
    swap(engine).deploy(isolated())
    swap(engine).deploy(_req())
    assert engine.serves() == {NAME: "new"} and PORT not in engine.box


@pytest.mark.parametrize("network, why", [(None, "no network"), ({"Internal": False}, "not internal")])
def test_a_network_with_a_way_out_is_refused_before_anything_is_touched(swap, network, why):
    engine = Engine()
    if network:
        engine.box["cs-agents"] = {**network, "State": {"Running": False}}
    with pytest.raises(DeployError, match=why):
        swap(engine).deploy(isolated())
    assert engine.serves() == {NAME: "old"}


@pytest.mark.parametrize(
    "code, out, err, ok, why",
    [
        (0, '{"tools": {}, "addresses": {}}', "", True, None),
        (1, '{"tools": {"t": {"network": "open"}}, "addresses": {}}', "reached", False, "is open"),
        (2, "", "cannot check with http://gw:8300: refused", False, "not checked: cannot check with"),
        (125, "", "no such image", False, "not checked: no such image"),
    ],
)
def test_a_deployment_that_can_go_around_the_gateway_is_unhealthy(monkeypatch, code, out, err, ok, why):
    monkeypatch.setenv("AGENTREL_SECRET_CS_PROBE_TOKEN", "probe-s3cr3t")
    a, sent = docker_local.DockerLocalAdapter(binary="none"), {}

    def docker(args, env=None):
        sent.update(args=args, env=env)
        return subprocess.CompletedProcess(args, code, out, err)

    monkeypatch.setattr(a, "_docker", docker)
    req = isolated(gateway="http://gw:8300", probe_token="secret:CS_PROBE_TOKEN")
    got = a._tried(req, req.target, {})
    assert (got.status == "healthy") == ok and got.details["boundary"]["ok"] == ok
    assert ok or why in got.details["reason"]
    # in the agent's own network, and the token is not on the command line
    assert sent["args"][sent["args"].index("--network") + 1] == f"container:{NAME}"
    assert sent["env"] == {"AGENTREL_PROBE_TOKEN": "probe-s3cr3t"} and "probe-s3cr3t" not in sent["args"]


def test_a_target_that_is_not_isolated_keeps_the_reference_it_had():
    assert "isolation" not in snapshot(_req().target)
    assert snapshot(isolated().target)["isolation"]["network"] == "cs-agents"
    with pytest.raises(ValueError, match="go together"):
        Isolation(network="cs-agents", gateway="http://gw:8300")


# ------------------------------------------------------------------ what the engine says about a container


def _seen(monkeypatch, info, answers=503):
    """The health of a container the engine describes as `info`, whose health endpoint says `answers`."""
    req = _req()
    labels = {docker_local.LABEL_DEPLOYMENT: req.deployment_id}
    policy = {"RestartPolicy": {"Name": info.pop("policy", "unless-stopped")}}
    whole = {"Image": req.artifact_digest, "Config": {"Labels": labels}, "HostConfig": policy, **info}
    a = docker_local.DockerLocalAdapter(binary="none")
    monkeypatch.setattr(a, "_inspect", lambda kind, ref: whole)
    reply = docker_local.httpx.Response(answers, json={})
    monkeypatch.setattr(docker_local.httpx, "get", lambda *_, **__: reply)
    return a.health(req, timeout_s=0, smoke=False)


def test_the_engine_starts_an_agent_and_its_port_again():
    req = isolated()
    for args in (docker_local.run_args(req, req.target), docker_local.port_args(req, req.target)):
        assert args[args.index("--restart") + 1] == "unless-stopped"


@pytest.mark.parametrize(
    "info, stopped, why",
    [
        ({"State": {"Status": "exited"}}, True, "somebody stopped"),
        ({"State": {"Status": "exited", "Error": "port is taken"}}, None, "container is exited"),
        ({"State": {"Status": "exited"}, "policy": "no"}, None, "container is exited"),  # from before
        ({"State": {"Status": "dead"}}, None, "container is dead"),
        (
            {"State": {"Status": "restarting", "Restarting": True, "Running": True}, "RestartCount": 3},
            None,
            "started again 3 times",
        ),
    ],
)
def test_why_a_container_does_not_run(monkeypatch, info, stopped, why):
    got = _seen(monkeypatch, info)
    assert got.status == "unhealthy" and why in got.details["reason"]
    assert got.details.get("stopped") is stopped


def test_a_container_that_was_started_again_and_answers_is_healthy(monkeypatch):
    got = _seen(monkeypatch, {"State": {"Status": "running", "Running": True}, "RestartCount": 2}, 200)
    assert got.status == "healthy" and got.details["restarts"] == 2


@pytest.mark.parametrize("kind", ["container", "network", "image"])
@pytest.mark.parametrize(
    "why",
    ["No such container: x", "context not found: meta.json: no such file or directory", "", "Kein Objekt"],
)
@pytest.mark.parametrize(
    "code, listed, there_is_none",
    [
        (0, "", True),
        (0, "other\nx-prev\nmy-x\n", True),
        (0, "other\nalias,x\n", False),  # it is there, and inspect failed for another reason
        (1, "", False),  # the engine does not answer
    ],
)
def test_only_the_engines_own_list_says_that_there_is_none(
    monkeypatch, kind, why, code, listed, there_is_none
):
    """The words of an error do not decide: "no such file" is also what a missing engine is called."""
    a = docker_local.DockerLocalAdapter(binary="none")

    def docker(args, env=None):
        assert args[0] == kind and args[1] in ("inspect", "ls")
        if args[1] == "ls":
            return subprocess.CompletedProcess(args, code, listed, "")
        return subprocess.CompletedProcess(args, 1, "", why)

    monkeypatch.setattr(a, "_docker", docker)
    if there_is_none:
        assert a._inspect(kind, "x") is None
        return
    with pytest.raises(DeployError, match="did not answer"):
        a._inspect(kind, "x")
