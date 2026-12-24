"""What is left on the engine when a local Docker deployment goes wrong: the container that served
before serves again, and is never removed before another one runs in its place."""

import subprocess

import pytest
from agentrel_api.modules.deployments.adapters import docker_local
from agentrel_api.modules.deployments.adapters.base import DeployError

from tests.unit.test_phase5_units import _req

NAME, PREV = "agentrel-cs-test", "agentrel-cs-test-prev"


class Engine:
    """Containers by name. `run` and `stop` can be told to refuse, or to give no answer in time."""

    def __init__(self, **how):
        self.box = {NAME: {"Id": "old", "State": {"Running": True}}}
        self.how, self.late = how, None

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
