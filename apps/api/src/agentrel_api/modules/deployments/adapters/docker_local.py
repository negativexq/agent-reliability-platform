"""Local Docker deployment adapter.

Talks to the Docker engine through the `docker` CLI with a fixed argument vector (never a
shell). Every value on the command line comes from operator configuration or is a validated
content-addressed image id, so web users cannot inject options or commands. Containers are
published on 127.0.0.1 only and run without capabilities, with a read-only root filesystem
and resource limits.

Swap procedure: verify the image, stop and rename the running container, start the new one,
and on a start failure restore the old container. A `docker run` that gives no answer in time
says nothing about the container: the engine is asked what there is. Until the new container
runs, the old one is never removed. Post-deploy health is checked by the worker; an unhealthy
result can trigger an automatic rollback (service layer).
"""

import contextlib
import json
import re
import subprocess
import time
from typing import Any

import httpx

from agentrel_api.core import templating
from agentrel_api.core.config import get_settings
from agentrel_api.modules.deployments.adapters.base import (
    DeployError,
    DeployRequest,
    DeployResult,
    HealthResult,
)
from agentrel_api.modules.deployments.targets import (
    IMAGE_ID,
    DockerLocalTarget,
    SmokeCheck,
    TargetConfigError,
    env_values,
    resolve_ref,
    resolve_secrets,
)


def _fill(value: Any, deployment_id: str) -> Any:
    if isinstance(value, str):
        return value.replace("{deployment_id}", deployment_id)
    if isinstance(value, dict):
        return {k: _fill(v, deployment_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, deployment_id) for v in value]
    return value


def smoke_check(endpoint: str, smoke: SmokeCheck, deployment_id: str) -> dict[str, Any]:
    """Sends the target's smoke request up to `attempts` times, until one passes. Returns the
    passing attempt, or the last failing one, with `attempts` (how many were sent) and the
    reasons of the earlier failures. A configuration error (a missing secret) is not retried."""
    earlier: list[str] = []
    for n in range(1, smoke.attempts + 1):
        out = _smoke_once(endpoint, smoke, deployment_id)
        out["attempts"] = n
        if out["ok"] or out.get("config_error") or n == smoke.attempts:
            if earlier:
                out["earlier_failures"] = earlier
            return out
        earlier.append(str(out.get("reason")))
        time.sleep(smoke.retry_delay_seconds)
    raise AssertionError("unreachable")


def _smoke_once(endpoint: str, smoke: SmokeCheck, deployment_id: str) -> dict[str, Any]:
    """One smoke request: {"ok": bool, ...}: the status, and for a reply that does not match,
    which terms failed with the value seen. Never the headers (they may hold secrets) or the
    whole reply."""
    from agentrel_api.modules.evaluations.evaluators.state import match_filter

    out: dict[str, Any] = {"ok": False, "request": f"{smoke.method} {smoke.path}"}
    try:
        headers = {k: resolve_ref(v, f"smoke header {k}") for k, v in smoke.headers.items()}
    except TargetConfigError as exc:
        out["reason"], out["config_error"] = str(exc), True
        return out
    try:
        r = httpx.request(
            smoke.method,
            endpoint + smoke.path,
            headers=headers,
            json=_fill(smoke.body, deployment_id) if smoke.body is not None else None,
            timeout=smoke.timeout_seconds,
        )
    except httpx.HTTPError as exc:
        out["reason"] = f"request failed: {type(exc).__name__}"
        return out
    out["http_status"] = r.status_code
    out["latency_ms"] = round(r.elapsed.total_seconds() * 1000)
    if r.status_code != smoke.expect_status:
        out["reason"] = f"status {r.status_code}, expected {smoke.expect_status}"
        return out
    if smoke.expect:
        try:
            body = r.json()
        except ValueError:
            out["reason"] = "the reply is not JSON"
            return out
        if not isinstance(body, dict):
            out["reason"] = "the reply is not a JSON object"
            return out
        failed = {k: str(v)[:80] for k, v in smoke.expect.items() if match_filter(body, {k: v}) is not True}
        if failed:
            fields = {k.partition("__")[0] for k in failed}
            seen = {f: str(templating.lookup(body, f, None))[:80] for f in sorted(fields)}
            out["reason"] = "the reply does not match: " + ", ".join(f"{k}={v}" for k, v in failed.items())
            out["seen"] = seen
            return out
    out["ok"] = True
    return out


LABEL_DEPLOYMENT = "org.agentrel.deployment"
LABEL_ENVIRONMENT = "org.agentrel.environment"
SAFE_ID = re.compile(r"^[0-9a-f-]{36}$")
SAFE_ENV = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SAFE_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.\-+_]{0,63}$")  # the agent version pattern


def run_args(req: DeployRequest, t: DockerLocalTarget) -> list[str]:
    """The `docker run` argument vector (without the binary). Pure, so it is unit-tested."""
    if not re.match(IMAGE_ID, req.artifact_digest):
        raise DeployError("artifact digest is not a content-addressed image id")
    if not SAFE_ID.match(req.deployment_id) or not SAFE_ENV.match(req.environment):
        raise DeployError("invalid deployment id or environment slug")
    if not SAFE_VERSION.match(req.version):
        raise DeployError("invalid agent version")
    literal, secret_names = env_values(t)
    args = [
        "run",
        "--detach",
        "--name",
        t.container_name,
        "--label",
        f"{LABEL_DEPLOYMENT}={req.deployment_id}",
        "--label",
        f"{LABEL_ENVIRONMENT}={req.environment}",
        "--publish",
        f"127.0.0.1:{t.host_port}:{t.container_port}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=16m",  # noqa: S108 - container-private tmpfs
        "--memory",
        t.resources.memory,
        "--cpus",
        t.resources.cpus,
        "--pids-limit",
        str(t.resources.pids),
        "--restart",
        "no",
    ]
    for h in t.extra_hosts:
        args += ["--add-host", h]
    for k in sorted(literal):
        args += ["--env", f"{k}={literal[k]}"]
    for k in sorted(secret_names):
        args += ["--env", k]  # value taken from the docker client's environment, never argv
    if "OTEL_RESOURCE_ATTRIBUTES" not in t.env:
        # the agent's spans name the version that runs: evaluation keeps only the spans of the
        # version it tests, and one target serves every version of the agent
        args += ["--env", f"OTEL_RESOURCE_ATTRIBUTES=service.version={req.version}"]
    args += ["--env", f"AGENTREL_DEPLOYMENT_ID={req.deployment_id}", req.artifact_digest]
    return args


def _running(info: dict[str, Any]) -> bool:
    return bool((info.get("State") or {}).get("Running"))


class DockerLocalAdapter:
    name = "docker_local"
    health_observable = True

    def __init__(self, binary: str | None = None, timeout_s: float = 60):
        self.binary = binary or get_settings().docker_binary
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------ docker CLI
    def _docker(self, args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        import os

        base = {
            k: v
            for k, v in os.environ.items()
            if k in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT")
        }
        try:
            return subprocess.run(  # noqa: S603 - fixed argv, no shell, validated values
                [self.binary, *args],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                env={**base, **(env or {})},
                check=False,
            )
        except FileNotFoundError as exc:
            raise DeployError(f"docker CLI not found ({self.binary})") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeployError(f"docker {args[0]} timed out") from exc

    def _inspect(self, kind: str, ref: str) -> dict[str, Any] | None:
        res = self._docker([kind, "inspect", "--format", "{{json .}}", ref])
        if res.returncode != 0:
            return None
        try:
            return json.loads(res.stdout)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _target(req: DeployRequest) -> DockerLocalTarget:
        if not isinstance(req.target, DockerLocalTarget):
            raise DeployError("target is not a docker_local target")
        return req.target

    def _container(self, name: str) -> dict[str, Any] | None:
        """`_inspect`, when the engine may not be answering."""
        try:
            return self._inspect("container", name)
        except DeployError:
            return None

    def _finish_earlier_swap(self, name: str, prev_name: str) -> None:
        """A swap that was cut off leaves the container that served last under `prev_name`. It goes
        only when another one runs in its place; else it gets its name back."""
        if self._inspect("container", prev_name) is None:
            return
        if _running(self._inspect("container", name) or {}):
            self._docker(["rm", "--force", prev_name])
            return
        self._docker(["rm", "--force", name])
        if self._docker(["rename", prev_name, name]).returncode != 0:
            raise DeployError(f"the container of an earlier deployment is still stopped as {prev_name}")

    def _back(self, name: str, prev_name: str, error: str) -> DeployError:
        """Puts the old container back and starts it; returns the error to raise, which says so
        when that did not work. Tried again: an engine that was slow to answer may still be
        making the container that has the name."""
        for attempt in range(3):
            if attempt:
                time.sleep(attempt)
            try:
                if self._inspect("container", prev_name) is not None:
                    self._docker(["rm", "--force", name])
                    if self._docker(["rename", prev_name, name]).returncode != 0:
                        continue
                if self._docker(["start", name]).returncode == 0:
                    return DeployError(error)
            except DeployError:
                continue
        return DeployError(f"{error}; the previous container could not be started again, and nothing serves")

    # ------------------------------------------------------------------ interface
    def verify_artifact(self, req: DeployRequest) -> dict[str, Any]:
        t = self._target(req)
        if not re.match(IMAGE_ID, req.artifact_digest):
            raise DeployError("artifact digest is not a content-addressed image id")
        info = self._inspect("image", req.artifact_digest)
        if info is None:
            raise DeployError(f"image {req.artifact_digest[:19]}… is not present on the Docker engine")
        if info.get("Id") != req.artifact_digest:
            raise DeployError("image id does not match the artifact digest")
        labels = (info.get("Config") or {}).get("Labels") or {}
        wanted = {**t.require_labels, "org.agentrel.version": req.version}
        wrong = {k: labels.get(k) for k, v in wanted.items() if labels.get(k) != v}
        if wrong:
            raise DeployError(f"image labels do not match the target/version requirements: {sorted(wrong)}")
        return {
            "image_id": info["Id"],
            "labels": {k: labels[k] for k in sorted(labels) if k.startswith("org.")},
        }

    def deploy(self, req: DeployRequest) -> DeployResult:
        t = self._target(req)
        image = self.verify_artifact(req)
        try:
            secrets = resolve_secrets(t)
        except TargetConfigError as exc:
            raise DeployError(str(exc)) from exc
        args = run_args(req, t)
        name, prev_name = t.container_name, f"{t.container_name}-prev"
        self._finish_earlier_swap(name, prev_name)
        had_old = self._inspect("container", name) is not None
        if had_old:
            try:
                self._docker(["stop", "--time", "10", name])
                moved = self._docker(["rename", name, prev_name]).returncode == 0
            except DeployError as exc:
                raise self._back(name, prev_name, str(exc)) from exc
            if not moved:
                self._docker(["start", name])
                raise DeployError("could not move the running container aside")
        try:
            res = self._docker(args, env=secrets)
            started, error = res.returncode == 0, f"docker run failed: {res.stderr.strip()[:300]}"
            container_id = res.stdout.strip()[:64]
        except DeployError as exc:  # no answer in time: it may run all the same
            info = self._container(name) or {}
            mine = ((info.get("Config") or {}).get("Labels") or {}).get(LABEL_DEPLOYMENT) == req.deployment_id
            started, error = mine and _running(info), str(exc)
            container_id = str(info.get("Id") or "")[:64]
        if not started:
            if had_old:
                raise self._back(name, prev_name, error)
            self._docker(["rm", "--force", name])
            raise DeployError(error)
        if had_old:
            with contextlib.suppress(DeployError):  # the new one serves; the next swap removes it
                self._docker(["rm", prev_name])
        return DeployResult(
            endpoint=t.endpoint,
            details={
                "container_id": container_id,
                "container_name": t.container_name,
                "image": image,
                "published": f"127.0.0.1:{t.host_port}",
                "replaced_previous_container": had_old,
            },
        )

    def health(
        self, req: DeployRequest, timeout_s: float | None = None, *, smoke: bool = True
    ) -> HealthResult:
        """Healthy only if the container runs *this* image (observed from the engine, not
        reported by the agent) and the health endpoint answers 200 within the timeout.
        `smoke=False` leaves out the target's real request, which can cost a model call."""
        t = self._target(req)
        deadline = time.monotonic() + (timeout_s if timeout_s is not None else t.health_timeout_seconds)
        last: dict[str, Any] = {}
        while True:
            info = self._inspect("container", t.container_name)
            if info is None:
                last = {"reason": "container not found"}
            else:
                state = info.get("State") or {}
                labels = (info.get("Config") or {}).get("Labels") or {}
                last = {
                    "running": bool(state.get("Running")),
                    "image": info.get("Image"),
                    "deployment_label": labels.get(LABEL_DEPLOYMENT),
                }
                if last["image"] != req.artifact_digest or last["deployment_label"] != req.deployment_id:
                    last["reason"] = "the container runs a different image or deployment"
                    return HealthResult("unhealthy", last)
                if last["running"]:
                    try:
                        r = httpx.get(t.endpoint + t.health_path, timeout=3)
                        last["http_status"] = r.status_code
                        if r.status_code == 200:
                            body = r.json() if "json" in r.headers.get("content-type", "") else {}
                            last["agent_health"] = {
                                k: body.get(k) for k in ("status", "variant", "version") if k in body
                            }
                            if t.smoke is None or not smoke:
                                return HealthResult("healthy", last)
                            # up is not able: one real request decides (an agent with no model
                            # provider answers its health endpoint all the same)
                            last["smoke"] = smoke_check(t.endpoint, t.smoke, req.deployment_id)
                            if not last["smoke"]["ok"]:
                                last["reason"] = f"smoke request failed: {last['smoke'].get('reason')}"
                            return HealthResult("healthy" if last["smoke"]["ok"] else "unhealthy", last)
                    except httpx.HTTPError as exc:
                        last["http_error"] = type(exc).__name__
                else:
                    last["reason"] = f"container is {state.get('Status', 'not running')}"
                    if state.get("Status") in ("exited", "dead"):
                        return HealthResult("unhealthy", last)
            if time.monotonic() >= deadline:
                return HealthResult("unhealthy", last)
            time.sleep(1)
