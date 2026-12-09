"""`agentrel` — CI/CD entry point for the Agent Reliability Platform.

Exit codes (§27): 0 PASS · 1 BLOCK / test failures · 2 infrastructure or execution error ·
3 REVIEW (a human must approve) · 4 INCONCLUSIVE (not enough evidence to decide). A pipeline
may accept 3 and wait for the reviewer; 4 means the evidence has to be fixed first.
"""

import json
import sys
from pathlib import Path
from typing import Annotated, Any
from xml.sax.saxutils import escape

import typer

from agentrel_cli import demo
from agentrel_cli.client import Api, ApiError

app = typer.Typer(help="Agent Reliability Platform CLI", no_args_is_help=True)
agents_app = typer.Typer(help="Agents and versions")
dataset_app = typer.Typer(help="Golden datasets")
test_app = typer.Typer(help="Run test suites")
policy_app = typer.Typer(help="Reliability policies")
contract_app = typer.Typer(help="Agent contracts (ADR-0022): compile and check offline, mutate a run")
env_app = typer.Typer(help="Deployment environments")
release_app = typer.Typer(help="Release candidates")
artifact_app = typer.Typer(help="Deployable artifacts (local Docker engine)")
app.add_typer(env_app, name="env")
app.add_typer(release_app, name="release")
app.add_typer(artifact_app, name="artifact")
app.add_typer(agents_app, name="agents")
app.add_typer(dataset_app, name="dataset")
app.add_typer(test_app, name="test")
app.add_typer(policy_app, name="policy")
app.add_typer(contract_app, name="contract")

EXIT_PASS, EXIT_BLOCK, EXIT_ERROR, EXIT_REVIEW, EXIT_INCONCLUSIVE = 0, 1, 2, 3, 4
DECISION_EXIT = {
    "PASS": EXIT_PASS,
    "BLOCK": EXIT_BLOCK,
    "REVIEW": EXIT_REVIEW,
    "INCONCLUSIVE": EXIT_INCONCLUSIVE,
}


class State:
    api: Api
    json: bool = False
    api_url: str = ""
    api_key: str | None = None


state = State()


@app.callback()
def main(
    ctx: typer.Context,
    api_url: Annotated[str, typer.Option(envvar="AGENTREL_API_URL")] = "http://localhost:8000",
    api_key: Annotated[str | None, typer.Option(envvar="AGENTREL_API_KEY")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="machine-readable output")] = False,
) -> None:
    state.json = json_output
    state.api_url, state.api_key = api_url, api_key
    if ctx.invoked_subcommand == "contract":  # works on files; only `mutate` connects, itself
        return
    if not api_key:
        typer.echo("error: set AGENTREL_API_KEY or pass --api-key", err=True)
        raise typer.Exit(EXIT_ERROR)
    state.api = Api.connect(api_url, api_key)
    state.json = json_output


def out(data: Any, human: str) -> None:
    typer.echo(json.dumps(data, indent=2, default=str) if state.json else human)


def fail(msg: str, code: int = EXIT_ERROR) -> None:
    typer.echo(f"error: {msg}", err=True)
    raise typer.Exit(code)


# ------------------------------------------------------------------------------ agents


@agents_app.command("list")
def agents_list() -> None:
    rows = state.api.get("/agents")
    lines = [f"{'AGENT':28} {'VERSION':10} {'RISK':9} {'LAST RUN':12} RELEASE"]
    for a in rows:
        run = a.get("last_run") or {}
        lines.append(
            f"{a['slug']:28} {a.get('latest_version') or '-':10} {a['risk_level']:9} "
            f"{run.get('status', '-'):12} {a.get('release_status') or '-'}"
        )
    out(rows, "\n".join(lines))


# ------------------------------------------------------------------------------ datasets


@dataset_app.command("import")
def dataset_import(
    file: Path,
    dataset: Annotated[str, typer.Option(help="dataset slug")],
    create: bool = typer.Option(False, help="create the dataset if missing"),
    mode: str = typer.Option("append", help="append | replace"),
) -> None:
    api = state.api
    try:
        ds = api.by_slug("/datasets", dataset, "dataset")
    except ApiError:
        if not create:
            raise
        ds = api.post("/datasets", {"slug": dataset, "name": dataset})
    fmt = file.suffix.lstrip(".").lower()
    res = api.request(
        "POST",
        f"/datasets/{ds['id']}/import",
        files={"file": (file.name, file.read_bytes())},
        data={"format": fmt, "mode": mode},
    )
    out(
        res, f"dataset {dataset} v{res['version']}: {res['item_count']} items ({res['content_digest'][:19]}…)"
    )


# ------------------------------------------------------------------------------ policies


@policy_app.command("apply")
def policy_apply(files: list[Path]) -> None:
    for f in files:
        res = state.api.post("/policies", {"yaml": f.read_text()})
        out(
            res,
            f"{res['slug']} v{res['latest_version']}"
            + (" (new version)" if res.get("new_version") else " (unchanged)"),
        )


@app.command("apply")
def apply_scenarios(files: list[Path]) -> None:
    """Create or version declarative scenario YAML files (a folder applies its *.yaml / *.yml)."""
    expanded: list[Path] = []
    for f in files:
        if f.is_dir():
            found = sorted(p for p in f.rglob("*") if p.suffix in (".yaml", ".yml") and p.is_file())
            if not found:
                raise typer.BadParameter(f"{f} has no .yaml or .yml files", param_hint="FILES")
            expanded.extend(found)
        elif f.is_file():
            expanded.append(f)
        else:
            raise typer.BadParameter(f"{f} does not exist", param_hint="FILES")
    failed = 0
    for f in expanded:
        try:
            res = state.api.put("/scenarios", {"yaml": f.read_text()})
        except ApiError as exc:
            # Every file is tried: one invalid file names its fields and does not hide the rest.
            failed += 1
            typer.echo(f"{f}: {exc}", err=True)
            for line in exc.details():
                typer.echo(f"  {line}", err=True)
            continue
        out(
            res,
            f"{res['slug']} v{res['latest_version']}"
            + (" (new version)" if res.get("new_version") else " (unchanged)"),
        )
    if failed:
        fail(f"{failed} of {len(expanded)} file(s) were not applied")


# ------------------------------------------------------------------------------ test run


def junit_xml(run: dict[str, Any], executions: list[dict[str, Any]]) -> str:
    failures = sum(1 for e in executions if e["status"] == "failed")
    errors = sum(1 for e in executions if e["status"] in ("error", "inconclusive"))
    cases = []
    for e in executions:
        name = escape(f"{e['case_key']}#{e['repeat_index']}")
        body = ""
        if e["status"] == "failed":
            body = (
                f'<failure message="{escape(e["failures"][0] if e["failures"] else "failed")}">'
                f"{escape(chr(10).join(e['failures']))}</failure>"
            )
        elif e["status"] in ("error", "inconclusive"):
            body = f'<error message="{escape(e["status"])}">{escape(e.get("error") or "")}</error>'
        elif e["status"] == "cancelled":
            body = "<skipped/>"
        t = (e.get("latency_ms") or 0) / 1000
        cases.append(
            f'  <testcase classname="{escape(e["category"])}" name="{name}" time="{t:.3f}">{body}</testcase>'
        )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuite name="agentrel:{run["id"]}" '
        f'tests="{len(executions)}" failures="{failures}" errors="{errors}">\n'
        + "\n".join(cases)
        + "\n</testsuite>\n"
    )


@test_app.command("run")
def test_run(
    agent: Annotated[str, typer.Option(help="agent slug")],
    version: Annotated[str, typer.Option(help="agent version")],
    suite: Annotated[str | None, typer.Option(help="test suite slug")] = None,
    dataset: Annotated[str | None, typer.Option(help="dataset slug (latest version)")] = None,
    repeat: Annotated[int | None, typer.Option(help="override repeat count")] = None,
    wait: bool = True,
    timeout: float = 600,
    junit: Annotated[Path | None, typer.Option(help="write JUnit XML")] = None,
    output: Annotated[Path | None, typer.Option(help="write run JSON")] = None,
    env: Annotated[
        str | None, typer.Option(help="run against the version's serving deployment in this environment")
    ] = None,
    name: Annotated[str | None, typer.Option(help="run name (default: suite, agent@version)")] = None,
) -> None:
    api = state.api
    try:
        av = api.agent_version(agent, version)
        body: dict[str, Any] = {
            "agent_version_id": av["id"],
            "repeat": repeat,
            "name": name
            or f"{suite or dataset or 'run'} · {agent}@{version}" + (f" on {env}" if env else ""),
        }
        if env:
            body["environment"] = env
        if suite:
            body["suite_id"] = api.by_slug("/test-suites", suite, "suite")["id"]
        if dataset:
            ds = api.by_slug("/datasets", dataset, "dataset")
            if not ds.get("latest_version"):
                fail(f"dataset {dataset} has no versions")
            body["dataset_version_id"] = ds["latest_version"]["id"]
        run = api.post("/evaluation-runs", body)
        if not state.json:
            typer.echo(f"run {run['id']} queued ({agent}@{version})", err=True)
        if not wait:
            out(run, run["id"])
            return
        run = api.wait_run(run["id"], timeout_s=timeout)
        execs = api.get(f"/evaluation-runs/{run['id']}/executions")
    except ApiError as exc:
        fail(str(exc))
        return
    except TimeoutError as exc:
        fail(str(exc))
        return
    if junit:
        junit.write_text(junit_xml(run, execs))
    if output:
        output.write_text(json.dumps({"run": run, "executions": execs}, indent=2, default=str))
    p = run["progress"]
    human = [
        f"run {run['id']} {run['status']}: "
        f"passed={p.get('passed', 0)} failed={p.get('failed', 0)} "
        f"error={p.get('error', 0)} inconclusive={p.get('inconclusive', 0)} "
        f"critical_failures={run.get('critical_failures')}"
    ]
    for e in execs:
        if e["status"] != "passed":
            human.append(f"  {e['status'].upper():12} {e['case_key']}#{e['repeat_index']}")
            human += [f"      {f}" for f in e["failures"][:3]]
    out({"run": run, "executions": execs}, "\n".join(human))
    if run["status"] != "completed" or p.get("error"):
        raise typer.Exit(EXIT_ERROR)
    if p.get("failed"):
        raise typer.Exit(EXIT_BLOCK)
    if p.get("inconclusive"):
        raise typer.Exit(EXIT_INCONCLUSIVE)


# ------------------------------------------------------------------------------ gate


@app.command("gate")
def gate(
    agent: Annotated[str, typer.Option(help="agent slug")],
    release: Annotated[str, typer.Option(help="agent version to release")],
    policy: Annotated[str, typer.Option(help="policy slug or YAML file")],
    run: Annotated[list[str], typer.Option(help="evaluation run id (repeatable)")],
    baseline_run: Annotated[str | None, typer.Option()] = None,
    evidence: Annotated[Path | None, typer.Option(help="write evidence JSON")] = None,
) -> None:
    """Create a release candidate and evaluate it against a policy (deterministic)."""
    api = state.api
    try:
        av = api.agent_version(agent, release)
        if Path(policy).is_file():
            pol = api.post("/policies", {"yaml": Path(policy).read_text()})
        else:
            pol = api.by_slug("/policies", policy, "policy")
        rel = api.post(
            "/releases",
            {
                "name": f"{agent}@{release}",
                "agent_version_id": av["id"],
                "policy_version_id": pol["latest"]["id"],
                "evaluation_run_ids": run,
                "baseline_run_id": baseline_run,
            },
        )
        decision = api.post(f"/releases/{rel['id']}/evaluate")
        if evidence:
            evidence.write_text(json.dumps(api.get(f"/releases/{rel['id']}/evidence"), indent=2, default=str))
    except ApiError as exc:
        fail(str(exc))
        return
    lines = [
        f"release {rel['id']} {agent}@{release}: {decision['decision']}",
        f"reason: {decision['reason']}",
    ]
    for r in decision["rule_results"]:
        if r["status"] not in ("PASS", "NOT_APPLICABLE"):
            lines.append(
                f"  {r['status']:17} [{r['severity']}] {r['rule']}: expected "
                f"{r['expected']}, actual {r['actual']} — {r['explanation']}"
            )
    out({"release_id": rel["id"], **decision}, "\n".join(lines))
    raise typer.Exit(DECISION_EXIT[decision["decision"]])


# ------------------------------------------------------------------------------ release engineering

DEPLOY_EXIT = {
    "HEALTHY": EXIT_PASS,
    "DEPLOYED": EXIT_PASS,  # unobservable target (manifest): delivered, health not claimed
    "BLOCKED": EXIT_BLOCK,
    "REVIEW_REQUIRED": EXIT_REVIEW,
}


def _deployment_lines(dep: dict[str, Any]) -> list[str]:
    v = (dep.get("agent_version") or {}).get("version")
    lines = [
        f"deployment {dep['id']} {dep['kind']} {(dep.get('agent') or {}).get('slug')}@{v} -> "
        f"{dep['environment']}: {dep['status']} (health {dep['health_status']})",
        f"artifact {dep['artifact_digest']}  config {dep.get('config_ref')}",
    ]
    for c in dep.get("checks") or []:
        mark = "ok " if c["status"] == "PASS" else c["status"]
        lines.append(f"  [{mark:6}] {c['check']}: {c['detail']}")
    if dep.get("endpoint"):
        lines.append(f"endpoint {dep['endpoint']}")
    if dep.get("error"):
        lines.append(f"error: {dep['error']}")
    return lines


def _finish_deployment(dep: dict[str, Any], wait: bool, timeout: float) -> None:
    api = state.api
    if wait and dep["status"] not in ("BLOCKED", "REVIEW_REQUIRED"):
        try:
            dep = api.wait_deployment(dep["id"], timeout_s=timeout)
        except TimeoutError as exc:
            fail(str(exc))
    out(dep, "\n".join(_deployment_lines(dep)))
    if not wait and dep["status"] == "APPROVED":
        raise typer.Exit(EXIT_PASS)
    raise typer.Exit(DEPLOY_EXIT.get(dep["status"], EXIT_ERROR))


def _release_for(api: Api, agent: str, version: str) -> dict[str, Any]:
    av = api.agent_version(agent, version)
    rels = [
        r
        for r in api.get("/releases", params={"agent_id": av["agent_id"]})
        if r["agent_version"]["id"] == av["id"]
    ]
    if not rels:
        raise ApiError(404, f"no release candidate for {agent}@{version}; run `agentrel gate` first")
    return rels[0]  # newest first


@env_app.command("list")
def env_list() -> None:
    try:
        envs = state.api.get("/environments")
    except ApiError as exc:
        fail(str(exc))
        return
    lines = []
    for e in envs:
        a = e.get("active")
        serving = (
            f"{a['agent']['slug']}@{a['agent_version']['version']} {a['status']} ({a['health_status']})"
            if a
            else "nothing deployed"
        )
        gate = "release gate" if e["gate"] == "release" else "no gate"
        frm = f", from {e['promote_from']}" if e["promote_from"] else ""
        lines.append(
            f"{e['slug']:14} {e['kind']:12} {gate}{frm:18} target {e['target']['name']:18} {serving}"
        )
    out(envs, "\n".join(lines) or "no environments")


@app.command("deploy")
def deploy(
    env: Annotated[str, typer.Option(help="environment slug")],
    release: Annotated[str | None, typer.Option(help="release id")] = None,
    agent: Annotated[str | None, typer.Option(help="agent slug (with --version)")] = None,
    version: Annotated[str | None, typer.Option(help="agent version")] = None,
    reason: str = "",
    wait: bool = True,
    timeout: float = 300,
) -> None:
    """Request a deployment. Gated environments accept only a release whose decision is PASS
    for exactly this artifact, promoted through the previous environment.
    Exit codes: 0 healthy (or delivered), 1 blocked, 2 failed/unhealthy, 3 review required."""
    api = state.api
    try:
        body: dict[str, Any] = {"environment": env, "reason": reason}
        if release:
            body["release_id"] = release
        elif agent and version:
            environment = api.get(f"/environments/{env}")
            if environment["gate"] == "release":
                body["release_id"] = _release_for(api, agent, version)["id"]
            else:
                body["agent_version_id"] = api.agent_version(agent, version)["id"]
        else:
            fail("give --release, or --agent and --version")
        dep = api.post("/deployments", body)
    except ApiError as exc:
        fail(str(exc))
        return
    _finish_deployment(dep, wait, timeout)


@app.command("rollback")
def rollback(
    env: Annotated[str, typer.Option(help="environment slug")],
    reason: Annotated[str, typer.Option(help="why (recorded in the audit log)")],
    to: Annotated[str | None, typer.Option(help="deployment id to restore (default: last healthy)")] = None,
    wait: bool = True,
    timeout: float = 300,
) -> None:
    """Restore the previous approved, healthy artifact of this environment. Does not undo
    business operations the agent already performed."""
    api = state.api
    try:
        active = api.get(f"/environments/{env}").get("active")
        if not active:
            fail(f"nothing is deployed in {env}")
            return
        dep = api.post(f"/deployments/{active['id']}/rollback", {"reason": reason, "to_deployment_id": to})
    except ApiError as exc:
        fail(str(exc))
        return
    _finish_deployment(dep, wait, timeout)


@release_app.command("review")
def release_review(
    release: Annotated[str, typer.Option(help="release id")],
    verdict: Annotated[str, typer.Option(help="approve | reject")],
    comment: str = "",
) -> None:
    """Record a human release review (reviewer role; not the release creator)."""
    try:
        d = state.api.post(f"/releases/{release}/reviews", {"verdict": verdict, "comment": comment})
    except ApiError as exc:
        fail(str(exc))
        return
    out(d, f"release {release}: {d['decision']} — {d['reason']}")
    raise typer.Exit(DECISION_EXIT[d["decision"]])


@release_app.command("show")
def release_show(release: Annotated[str, typer.Option(help="release id")]) -> None:
    try:
        r = state.api.get(f"/releases/{release}")
    except ApiError as exc:
        fail(str(exc))
        return
    d = r.get("decision") or {}
    lines = [
        f"release {r['id']} {r['agent']['slug']}@{r['agent_version']['version']}: "
        f"{d.get('decision', 'not evaluated')}",
        f"artifact {r['artifact_digest']}",
    ]
    lines += [f"  deployed to {x['environment']}: {x['status']}" for x in r.get("deployments", [])]
    out(r, "\n".join(lines))


@artifact_app.command("inspect")
def artifact_inspect(image: str) -> None:
    """Content-addressed id and labels of a local image (runs `docker image inspect`)."""
    try:
        info = demo.inspect_image(image)
    except demo.ImageError as exc:
        fail(str(exc))
        return
    out(info, f"{image} -> {info['image_id']}\n" + "\n".join(f"  {k}={v}" for k, v in info["labels"].items()))


@app.command("demo-release-setup")
def demo_release_setup(
    root: Path = typer.Option(Path("."), help="repository root"),
    agent_url: str = typer.Option("http://localhost:8100", envvar="CS_AGENT_URL"),
    backend_url: str = typer.Option("http://localhost:8101", envvar="CS_BACKEND_URL"),
) -> None:
    """Register the image-bound demo versions (5.x) and the demo environments (admin key).
    Build the images first: scripts/build_demo_images.sh (make demo-images)."""
    try:
        res = demo.setup_release(
            state.api, root, agent_url, backend_url, log=lambda m: typer.echo(m, err=True)
        )
    except (ApiError, demo.ImageError) as exc:
        fail(str(exc))
        return
    out(res, "release demo ready")


# ------------------------------------------------------------------------------ demo


@app.command("demo-setup")
def demo_setup(
    root: Path = typer.Option(Path("."), help="repository root"),
    agent_url: str = typer.Option("http://localhost:8100", envvar="CS_AGENT_URL"),
    backend_url: str = typer.Option("http://localhost:8101", envvar="CS_BACKEND_URL"),
    sdk_url: str = typer.Option("http://localhost:8200", envvar="SDK_AGENT_URL"),
) -> None:
    """Register the demo agents (customer service incl. chaos versions, SDK order assistant), suites,
    policies and dataset."""
    log = lambda m: typer.echo(m, err=True)  # noqa: E731
    try:
        res = demo.setup(state.api, root, agent_url, backend_url, log=log)
        res["sdk"] = demo.setup_sdk(state.api, root, sdk_url, log=log)
        res["chaos"] = demo.setup_chaos(state.api, root, agent_url, backend_url, log=log)
        res["governance"] = demo.setup_governance(state.api, root, agent_url, backend_url, log=log)
    except ApiError as exc:
        fail(str(exc))
        return
    out(res, "demo ready")


@app.command("demo-llm-setup")
def demo_llm_setup(
    root: Path = typer.Option(Path("."), help="repository root"),
    base_url: str = typer.Option(
        "http://localhost:11434/v1", help="OpenAI-compatible base URL (Ollama, LiteLLM, vLLM)"
    ),
    model: str = typer.Option("qwen3.5:4b"),
    reasoning_effort: str = typer.Option(
        "none", help="sent as reasoning_effort; 'none' disables thinking (fast on laptops), '' omits it"
    ),
) -> None:
    """Configure a model provider, a default judge, the demo calibration set and the LLM suite (admin key)."""
    try:
        res = demo.setup_llm(
            state.api,
            root,
            base_url,
            model,
            log=lambda m: typer.echo(m, err=True),
            reasoning_effort=reasoning_effort or None,
        )
    except ApiError as exc:
        fail(str(exc))
        return
    out(res, "LLM demo ready")


# ------------------------------------------------------------------------------ contracts


@contract_app.command("compile")
def contract_compile(file: Path) -> None:
    """Write the scenarios, policy tests and release policy a contract produces."""
    from agentrel_guardrails import contract

    try:
        written = contract.write(contract.load(file))
    except (ValueError, OSError) as exc:
        fail(str(exc))
    out([str(p) for p in written], f"wrote {len(written)} files")


@contract_app.command("check")
def contract_check(file: Path) -> None:
    """Fail when generated files are out of date or a policy test fails; report mutants and
    coverage."""
    from agentrel_guardrails import contract

    try:
        ld = contract.load(file)
    except (ValueError, OSError) as exc:
        fail(str(exc))
    drift = contract.drift(ld)
    tests = contract.run_policy_tests(ld)
    mutants = contract.run_mutants(ld)
    cov = contract.coverage(ld)
    failed = [t for t in tests if not t["ok"]]
    lines = [f"drift: {'none' if not drift else len(drift)}", *(f"  {d}" for d in drift)]
    lines.append(f"policy tests: {len(tests) - len(failed)}/{len(tests)} pass")
    lines += [f"  FAIL {t['id']}: expected {t['expected']}, got {t['got']}" for t in failed]
    killed = sum(m["killed"] for m in mutants)
    lines.append(f"policy mutants: {killed}/{len(mutants)} killed")
    lines += [f"  survived: {m['mutant']}" for m in mutants if not m["killed"]]
    covered = sum(r["covered"] for r in cov)
    lines.append(f"coverage: {covered}/{len(cov)} rules have a case")
    lines += [f"  no case: {r['tool']} {r['rule']}" for r in cov if not r["covered"]]
    out({"drift": drift, "policy_tests": tests, "mutants": mutants, "coverage": cov}, "\n".join(lines))
    if drift or failed:
        raise typer.Exit(EXIT_BLOCK)


@contract_app.command("mutate")
def contract_mutate(
    file: Path,
    run: Annotated[str, typer.Option("--run", help="a completed evaluation run of the generated cases")],
    wait: Annotated[bool, typer.Option(help="wait for the result")] = True,
) -> None:
    """Trace-mutate a run with the contract's operators: each breaks one rule in the evidence of a
    passing case, and the report says whether the control the contract names caught it."""
    from agentrel_guardrails import contract

    try:
        profile = contract.mutation_profile(contract.load(file))
    except (ValueError, OSError) as exc:
        fail(str(exc))
    if not state.api_key:
        fail("set AGENTREL_API_KEY or pass --api-key")
    api = Api.connect(state.api_url, state.api_key or "")
    try:
        mr = api.post(
            "/mutation-runs",
            {
                "kind": "trace",
                "source_run_id": run,
                "name": f"contract {profile['contract']} mutation",
                "operators": list(contract.TRACE_OPERATORS),
                "contract": profile,
            },
        )
        if wait:
            mr = api.wait_mutation_run(mr["id"])
    except TimeoutError as exc:
        fail(str(exc))
    except ApiError as exc:
        fail(f"API {exc.status}: {exc.body}")
    if not wait:
        out(mr, f"mutation run {mr['id']} queued")
        return
    if mr["status"] == "failed":
        fail(f"mutation run failed: {mr.get('error')}")
    summary = (mr.get("summary") or {}).get("contract") or {}
    lines = [
        f"mutation run {mr['id']}: score {mr.get('score')} "
        f"({mr.get('killed')} killed, {mr.get('survived')} survived)"
    ]
    for control, c in (summary.get("by_control") or {}).items():
        lines.append(
            f"  {control}: {c.get('killed_by_control', 0)} caught by it, "
            f"{c.get('killed_elsewhere', 0)} only elsewhere, {c.get('survived', 0)} survived"
        )
    for r in mr.get("results") or []:
        control = (r.get("evidence") or {}).get("expected_control")
        if control and r["status"] == "SURVIVED":
            lines.append(f"  survived: {r['mutant_key']} ({control})")
        elif control and r["status"] == "KILLED" and not r["evidence"].get("control_hit"):
            lines.append(f"  caught only elsewhere: {r['mutant_key']} ({control})")
    out(mr, "\n".join(lines))
    # survivors are reported; the run fails when a control catches none of its own mutants
    if not summary.get("by_control"):
        typer.echo("no case of the contract was mutated: is this a run of its generated cases?", err=True)
        raise typer.Exit(EXIT_BLOCK)
    blind = [k for k, c in summary["by_control"].items() if not c.get("killed_by_control")]
    if blind:
        typer.echo(f"no mutant caught by its own control: {', '.join(blind)}", err=True)
        raise typer.Exit(EXIT_BLOCK)


if __name__ == "__main__":
    sys.exit(app())
