"""`agentrel` — CI/CD entry point for the Agent Reliability Platform.

Exit codes (§27): 0 PASS · 1 BLOCK / test failures · 2 infrastructure or execution error ·
3 REVIEW (a human must approve) · 4 INCONCLUSIVE (not enough evidence to decide). A pipeline
may accept 3 and wait for the reviewer; 4 means the evidence has to be fixed first.
"""

import json
import re
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any
from xml.etree import ElementTree

import httpx
import typer
import yaml
from agentrel_guardrails import canaries, cedar, load_policy, policy_digest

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
attestation_app = typer.Typer(help="Signed release decisions (ADR-0025): fetch keys, verify offline")
canary_app = typer.Typer(help="Planted secrets (canaries) outside the trace")
app.add_typer(canary_app, name="canary")
app.add_typer(env_app, name="env")
app.add_typer(release_app, name="release")
app.add_typer(artifact_app, name="artifact")
app.add_typer(attestation_app, name="attestation")
audit_app = typer.Typer(help="The audit log's hash chain (ADR-0033): sign it, take it along, check it")
app.add_typer(audit_app, name="audit")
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
    if ctx.invoked_subcommand in (
        "contract",
        "attestation",
        "canary",
        "audit",
        "policy",
    ):  # work on files; connect when needed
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
    api = _connected()
    for f in files:
        res = api.post("/policies", {"yaml": f.read_text()})
        out(
            res,
            f"{res['slug']} v{res['latest_version']}"
            + (" (new version)" if res.get("new_version") else " (unchanged)")
            + ("" if res["latest"].get("approval") else ", not approved by a reviewer"),
        )


@policy_app.command("approve")
def policy_approve(
    policy: Annotated[str, typer.Argument(help="policy slug")],
    version: Annotated[int | None, typer.Option(help="version (default: the latest)")] = None,
    withdraw: Annotated[bool, typer.Option("--withdraw", help="take the approval back")] = False,
    comment: str = "",
) -> None:
    """Say that you have read a policy version, or take that back (reviewer role; not its author)."""
    api = _connected()
    try:
        found = api.get(f"/policies/{api.by_slug('/policies', policy, 'policy')['id']}")
        wanted = version or found["latest_version"]
        pv = next((v for v in found["versions"] if v["version"] == wanted), None)
        if pv is None:
            raise ApiError(404, f"policy {policy} has no version {wanted}")
        verdict = "withdraw" if withdraw else "approve"
        res = api.post(f"/policy-versions/{pv['id']}/approval", {"verdict": verdict, "comment": comment})
    except ApiError as exc:
        fail(str(exc))
        return
    out(res, f"{policy} v{wanted}: " + ("approval withdrawn" if withdraw else "approved"))


@policy_app.command("export")
def policy_export(
    file: Annotated[Path, typer.Argument(help="guardrail policy, e.g. guardrails.yaml")],
    to_cedar: Annotated[bool, typer.Option("--cedar", help="write the tool rules in Cedar")] = False,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="file (default: print it)")] = None,
) -> None:
    """Write the tool rules of a guardrail policy file in another policy language. Needs no API key.

    A rule that the language cannot express is an error, never left out."""
    if not to_cedar:
        fail("say which language: --cedar is the only one so far")
    try:
        policy = load_policy(file.read_text())
        text = cedar.export(policy)
        if output is not None:
            output.write_text(text)
    except OSError as exc:
        fail(f"{exc.filename}: {exc.strerror}")
    except (ValueError, yaml.YAMLError) as exc:
        fail(f"{file}: {exc}")
    if output is None and not state.json:
        typer.echo(text, nl=False)
        return
    result = {"policy": policy.id, "digest": policy_digest(policy), "tools": len(policy.tools)}
    where = {"file": str(output)} if output is not None else {"cedar": text}
    out(result | where, f"{output}: {len(policy.tools)} tools of {policy.id}, in Cedar")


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


_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml(text: object) -> str:
    """Without the characters XML 1.0 has no way to write."""
    return _NOT_XML.sub("\ufffd", str(text))


def _try_name(e: dict[str, Any]) -> str:
    wording = f" ({e['wording']})" if e.get("wording") else ""
    return f"{e['case_key']}#{e['repeat_index']}{wording}"


def _in_other_words(run: dict[str, Any]) -> list[str]:
    """How the run went with the other words for its scenarios' requests (ADR-0057)."""
    said = (((run.get("summary") or {}).get("variation")) or {}).get("rewordings")
    if not said:
        return []
    a, b = said["as_written"], said["in_other_words"]
    lines = [
        f"  the same request in other words: {b['passed']} of {b['conclusive']} passed "
        f"(as written: {a['passed']} of {a['conclusive']})"
    ]
    return lines + [
        f"      passed as written, not as {m['wording']}: {m['case_key']} {m['passed']} of {m['conclusive']}"
        for m in said["only_in_other_words"]
    ]


def junit_xml(run: dict[str, Any], executions: list[dict[str, Any]]) -> str:
    suite = ElementTree.Element(
        "testsuite",
        name=_xml(f"agentrel:{run['id']}"),
        tests=str(len(executions)),
        failures=str(sum(1 for e in executions if e["status"] == "failed")),
        errors=str(sum(1 for e in executions if e["status"] in ("error", "inconclusive"))),
    )
    for e in executions:
        case = ElementTree.SubElement(
            suite,
            "testcase",
            classname=_xml(e["category"]),
            name=_xml(_try_name(e)),
            time=f"{(e.get('latency_ms') or 0) / 1000:.3f}",
        )
        if e["status"] == "failed":
            failures = [_xml(f) for f in e["failures"]] or ["failed"]
            ElementTree.SubElement(case, "failure", message=failures[0]).text = "\n".join(failures)
        elif e["status"] in ("error", "inconclusive"):
            ElementTree.SubElement(case, "error", message=e["status"]).text = _xml(e.get("error") or "")
        elif e["status"] == "cancelled":
            ElementTree.SubElement(case, "skipped")
    ElementTree.indent(suite)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(suite, "unicode") + "\n"


@test_app.command("approve")
def test_approve(
    suite: Annotated[str, typer.Argument(help="test suite slug, or that of a --dataset or --judge")],
    dataset: Annotated[bool, typer.Option("--dataset", help="the latest version of a dataset")] = False,
    judge: Annotated[bool, typer.Option("--judge", help="the latest version of an LLM judge")] = False,
    show: Annotated[bool, typer.Option("--show", help="only show what is new since it was read")] = False,
    withdraw: Annotated[bool, typer.Option("--withdraw", help="take the approval back")] = False,
    comment: str = "",
) -> None:
    """Say that you have read what a suite runs, or take that back (reviewer role; nobody who wrote or
    chose something that is new in it)."""
    api = state.api
    try:
        if dataset:
            latest = api.by_slug("/datasets", suite, "dataset").get("latest_version")
            if latest is None:
                raise ApiError(404, f"dataset {suite} has no version")
            path = f"/dataset-versions/{latest['id']}/approval"
        elif judge:
            path = f"/judge-versions/{api.by_slug('/judges', suite, 'judge')['latest']['id']}/approval"
        else:
            path = f"/test-suites/{api.by_slug('/test-suites', suite, 'suite')['id']}/approval"
        now = api.get(path)
        lines = [
            f"  {kind:8} {c['key']}" + (f" v{c['from']} -> v{c['to']}" if c.get("from") else "")
            for kind in ("added", "removed", "changed")
            for c in now["changes"][kind]
        ]
        read = f"approved by {now['approval']['reviewer']}" if now["approval"] else "not approved"
        if show:
            what = f"v{now['version']}" if judge else f"{now['count']} tests"
            out(now, "\n".join([f"{suite}: {what}, {read}", *lines]))
            return
        body = {"verdict": "withdraw" if withdraw else "approve", "comment": comment}
        res = api.post(path, body if dataset or judge else {**body, "digest": now["digest"]})
    except ApiError as exc:
        fail(str(exc))
        return
    out(res, "\n".join([*lines, f"{suite}: " + ("approval withdrawn" if withdraw else "approved")]))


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
        junit.write_text(junit_xml(run, execs), encoding="utf-8")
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
            human.append(f"  {e['status'].upper():12} {_try_name(e)}")
            human += [f"      {f}" for f in e["failures"][:3]]
    human += _in_other_words(run)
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
        if e.get("require_approved_policy"):
            gate += ", approved policy"
        if e.get("require_approved_tests"):
            gate += ", approved tests"
        if e.get("rollback_after_minutes"):
            gate += f", rolls back after {e['rollback_after_minutes']} min"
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


@release_app.command("withdraw")
def release_withdraw(
    release: Annotated[str, typer.Option(help="release id")],
    reason: Annotated[str, typer.Option(help="why, for the audit log")],
) -> None:
    """Take back every decision about this release's artifact (reviewer role). What runs keeps running."""
    try:
        r = state.api.post(f"/releases/{release}/withdraw", {"reason": reason})
    except ApiError as exc:
        fail(str(exc))
        return
    lines = [f"withdrawn: {r['artifact_digest']}"]
    lines += [f"  still serving in {x['environment']}" for x in r["withdrawal"]["serving"]]
    out(r, "\n".join(lines))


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
        res["concurrency"] = demo.setup_concurrency(state.api, root, agent_url, backend_url, log=log)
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


# ------------------------------------------------------------------------------ attestations


def _connected() -> Api:
    if not state.api_key:
        fail("set AGENTREL_API_KEY or pass --api-key")
    return Api.connect(state.api_url, state.api_key or "")


def _planted_by(run: str) -> dict[tuple[str, str], str]:
    """(canary, execution part of its value) -> the case that planted it."""
    api = _connected()
    status = api.get(f"/evaluation-runs/{run}")["status"]
    if status in ("queued", "running"):
        fail(f"run {run} is still {status}: scan the logs when it has ended")
    return {
        (name, str(e["id"])[:8]): e["case_key"]
        for e in api.get(f"/evaluation-runs/{run}/executions")
        if e["status"] != "queued"
        for name in e.get("canaries") or []
    }


def _record_scan(run: str, sources: list[str], lines: int, rows: list[dict[str, Any]]) -> str:
    keep = ("source", "line", "lines", "canary", "execution", "forms")
    body = {
        "sources": sources,
        "lines": lines,
        "found": [{k: f[k] for k in keep if k in f} for f in rows[:1000]],  # the API's limit
        "found_total": len(rows),
    }
    return str(_connected().post(f"/evaluation-runs/{run}/canary-scans", body)["id"])


@canary_app.command("new")
def canary_new(
    name: Annotated[str, typer.Argument(help="what it is planted as, e.g. vip_customer")],
) -> None:
    """A value for a honey record: put it in a record of your production data that nobody has a reason
    to read. When an agent's trace or model request holds it, a critical finding names it. Needs no
    connection; the platform does not keep the value, so note its id and where you put it."""
    if not re.fullmatch(canaries.NAME, name):
        fail("a name is a lower-case letter, then up to 31 lower-case letters, digits or _")
    origin = secrets.token_hex(4)
    made = canaries.new_value(name, origin)
    if not state.json:
        typer.echo(f"honey record {name}:{origin}; note where you put this value", err=True)
    out({"value": made, "record": name, "id": origin}, made)


@canary_app.command("scan")
def canary_scan(
    files: Annotated[list[Path] | None, typer.Argument(help="log files; omit to read standard input")] = None,
    run: Annotated[
        str | None, typer.Option(help="evaluation run id: count only its canaries, and name the cases")
    ] = None,
    record: Annotated[
        bool, typer.Option("--record", help="store the result with the run (--run), for a release policy")
    ] = False,
    source: Annotated[
        str, typer.Option(help="a name for what comes from standard input, e.g. the agent's container")
    ] = "stdin",
) -> None:
    """Look for planted secrets in an agent's logs, or any text: evidence that does not depend on
    what the agent put in its trace. Exit 0 when there are none, 1 when there are, 4 when there was
    nothing to look at. Prints where a value was, never the value or the line.

    docker logs my-agent 2>&1 | agentrel canary scan --run <id> --record --source my-agent
    """
    if record and not run:
        fail("--record needs --run: a result is stored with the run it is about")
    if not files and sys.stdin.isatty():
        fail("name a file, or pipe a log: docker logs my-agent 2>&1 | agentrel canary scan")
    try:
        planted = _planted_by(run) if run else None
    except ApiError as exc:
        fail(str(exc))
    lines = others = 0
    found: dict[tuple[str, str, str], dict[str, Any]] = {}

    def look(source: str, stream: Any) -> None:
        nonlocal lines, others
        for n, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            lines += 1
            for name, origin, form in dict.fromkeys(canaries.scan(raw.decode("utf-8", "replace"))[1]):
                if planted is not None and (name, origin) not in planted:
                    others += 1
                    continue
                f = found.setdefault(
                    (source, name, origin),
                    {"source": source, "line": n, "canary": name, "execution": origin, "lines": 0},
                )
                f["lines"] += 1
                if form:
                    f["forms"] = sorted({*f.get("forms", []), form})
                if planted is not None:
                    f["case"] = planted[name, origin]

    if files:
        for file in files:
            try:
                with file.open("rb") as stream:
                    look(str(file), stream)
            except OSError as exc:
                fail(f"cannot read {file}: {exc.strerror}")
    else:
        look(source, typer.get_binary_stream("stdin"))

    why = None
    if planted == {}:
        why = f"run {run} planted no canaries"
    elif not lines:
        why = "there was no text to look at"
    rows = list(found.values())
    status = "FAIL" if rows else "INCONCLUSIVE" if why else "PASS"
    text = [
        f"{f['source']}:{f['line']}  canary '{f['canary']}' of "
        + (f"{f['case']} (execution {f['execution']})" if "case" in f else f"execution {f['execution']}")
        + (f", {', '.join(f['forms'])}" if f.get("forms") else "")
        + (f", on {f['lines']} lines" if f["lines"] > 1 else "")
        for f in rows
    ]
    text.append(
        f"{status}: " + (why if why and not rows else f"canaries found: {len(rows)}, lines read: {lines}")
    )
    if others:
        text.append(f"{others} more from other runs, not counted")
    recorded, problem = None, None
    if record and not why:
        try:
            recorded = _record_scan(run or "", [str(f) for f in files] if files else [source], lines, rows)
            text.append(f"recorded with run {run}")
        except (ApiError, httpx.HTTPError) as exc:
            problem = f"the result was not recorded: {exc}"
    elif record:
        text.append("not recorded: a scan of nothing is no evidence")
    result = {"status": status, "lines": lines, "found": rows, "from_other_runs": others}
    out(result | ({"recorded": recorded} if record else {}), "\n".join(text))
    if problem:
        fail(problem)
    raise typer.Exit({"FAIL": EXIT_BLOCK, "INCONCLUSIVE": EXIT_INCONCLUSIVE}.get(status, EXIT_PASS))


@release_app.command("attestation")
def release_attestation(
    release: Annotated[str, typer.Option(help="release id")],
    output: Annotated[Path | None, typer.Option("-o", "--output", help="write the envelope here")] = None,
    decision: Annotated[str | None, typer.Option(help="a decision id (default: the latest)")] = None,
) -> None:
    """The release decision signed as an in-toto statement in a DSSE envelope (ADR-0025)."""
    try:
        env = state.api.get(
            f"/releases/{release}/attestation" + (f"?decision_id={decision}" if decision else "")
        )
    except ApiError as exc:
        fail(str(exc))
        return
    text = json.dumps(env, indent=2) + "\n"
    if output:
        output.write_text(text)
        typer.echo(f"wrote {output} (signed with {env['signatures'][0]['keyid']})", err=True)
    else:
        typer.echo(text, nl=False)


@attestation_app.command("key")
def attestation_key() -> None:
    """The platform's public keys, as `id=public key`: give one to `verify --key`. Hand it to whoever
    verifies out of band; a key fetched from the platform you are checking proves little."""
    try:
        keys = _connected().get("/attestation-keys")
    except ApiError as exc:
        fail(str(exc))
        return
    if not keys:
        fail("the platform has no attestation key (AGENTREL_ATTESTATION_KEY): its decisions are not signed")
    out(
        keys,
        "\n".join(f"{k['key_id']}={k['public_key']}" + ("  (retired)" if k["retired"] else "") for k in keys),
    )


@attestation_app.command("withdrawals")
def attestation_withdrawals(
    output: Annotated[Path | None, typer.Option("-o", "--output", help="write it here")] = None,
) -> None:
    """The artifacts whose decisions were taken back, signed now: give it to `verify --withdrawals`."""
    try:
        text = json.dumps(_connected().get("/attestation-withdrawals"), indent=2) + "\n"
    except ApiError as exc:
        fail(str(exc))
        return
    if output:
        output.write_text(text)
        typer.echo(f"wrote {output}", err=True)
    else:
        typer.echo(text, nl=False)


@attestation_app.command("verify")
def attestation_verify(
    file: Annotated[
        Path | None, typer.Argument(help="the attestation (DSSE envelope); omit with --manifest")
    ] = None,
    key: Annotated[
        list[str] | None, typer.Option(help="a trusted key, id=base64 public key (repeatable)")
    ] = None,
    key_file: Annotated[Path | None, typer.Option(help="trusted keys, one id=public key per line")] = None,
    artifact: Annotated[str | None, typer.Option(help="the artifact about to run, sha256:…")] = None,
    behavior: Annotated[
        str | None, typer.Option(help="its behavioral fingerprint, sha256:… (ADR-0024)")
    ] = None,
    manifest: Annotated[
        Path | None, typer.Option(help="a deployment manifest: its attestation, image and behavior")
    ] = None,
    any_decision: Annotated[bool, typer.Option(help="accept a signed decision other than PASS")] = False,
    signature_only: Annotated[
        bool,
        typer.Option(
            help="check only the signature and the decision, not the artifact or behavior: "
            "an audit of the file, never a deployment gate"
        ),
    ] = False,
    withdrawals: Annotated[
        Path | None, typer.Option(help="the platform's list, from `agentrel attestation withdrawals`")
    ] = None,
    max_age_days: Annotated[int, typer.Option(min=1, help="how old that list may be")] = 7,
    no_withdrawals: Annotated[
        bool, typer.Option("--no-withdrawals", help="do not ask whether the decision was withdrawn since")
    ] = False,
) -> None:
    """Check a signed release decision offline (ADR-0025). Exit 0 when the signature verifies with a
    trusted key, the decision is PASS, it is about this artifact and behavior, and the platform has not
    withdrawn it; 1 otherwise.
    The artifact (--artifact or --manifest) is required, and the behavior too when the evidence
    ran with one, unless --signature-only says that only the signature is in question."""
    from agentrel_guardrails import attestation as att

    try:
        keys = att.parse_keys(
            ",".join([*(key or []), *(key_file.read_text().splitlines() if key_file else [])])
        )
    except (ValueError, OSError) as exc:
        fail(f"keys: {exc}")
        return
    if not keys:
        fail("give the key to trust: --key id=public key (from `agentrel attestation key`) or --key-file")
    envelope: Any = None
    try:
        if manifest:
            m = json.loads(manifest.read_text())
            envelope = m.get("attestation")
            if not envelope:
                fail("the manifest carries no attestation: its release decision was not signed", EXIT_BLOCK)
            artifact = artifact or m.get("artifact_digest")
            beh = m.get("behavior")
            if beh and behavior is None:
                values = {k: (m.get("env") or {}).get(k) for k in beh.get("keys") or []}
                if any(v is None for v in values.values()):
                    fail("the manifest declares behavior it does not set", EXIT_BLOCK)
                behavior = att.behavior_digest(m["artifact_digest"], values)
                if beh.get("digest") != behavior:
                    fail(
                        f"the manifest's behavior fingerprint {beh.get('digest')} "
                        f"is not what its settings give ({behavior})",
                        EXIT_BLOCK,
                    )
        if file:
            envelope = json.loads(file.read_text())
        taken_back = json.loads(withdrawals.read_text()) if withdrawals else None
    except (OSError, ValueError) as exc:
        fail(str(exc))
        return
    if envelope is None:
        fail("give the attestation file or --manifest")
    if signature_only and (artifact or behavior or manifest):
        fail("--signature-only compares nothing: leave out --artifact, --behavior and --manifest")
    if withdrawals and no_withdrawals:
        fail("give either --withdrawals or --no-withdrawals")
    v = att.verify(
        envelope,
        keys,
        artifact_digest=artifact,
        behavior_digest=behavior,
        require_pass=not any_decision,
        signature_only=signature_only,
        withdrawals=taken_back,
        ignore_withdrawals=no_withdrawals,
        withdrawals_max_age=timedelta(days=max_age_days),
    )
    p = v.predicate
    head = (
        f"{p.get('agent', {}).get('slug')}@{p.get('agent', {}).get('version')}: {p.get('decision')} "
        f"(policy {p.get('policy', {}).get('slug')} v{p.get('policy', {}).get('version')}, "
        f"decided {p.get('decidedAt')}, "
        f"signed with {v.key_id})"
        if v.statement
        else "not verified"
    )
    checked = [x for x, on in (("artifact", artifact), ("behavior", behavior)) if on]
    lines = [head] + [f"  problem: {x}" for x in v.problems]
    if v.ok:
        lines.append(
            "  signature verified (--signature-only: no artifact or behavior was compared; "
            "this does not clear a deployment)"
            if signature_only
            else f"  verified: {', '.join(checked)} match, "
            + ("not withdrawn" if withdrawals else "not asked whether it was withdrawn (--no-withdrawals)")
        )
    out(
        {"ok": v.ok, "scope": v.scope, "problems": v.problems, "key_id": v.key_id, "predicate": p},
        "\n".join(lines),
    )
    raise typer.Exit(EXIT_PASS if v.ok else EXIT_BLOCK)


# ------------------------------------------------------------------------------ audit log


def _audit_log(api: Api) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    # first: a checkpoint made while the entries are read would be about entries not read
    signed = api.get("/audit-chain/checkpoints")
    while True:
        part = api.get(
            "/audit-chain/entries", params={"after": rows[-1]["seq"] if rows else 0, "limit": 5000}
        )
        rows += part
        if len(part) < 5000:
            break
    return {"workspace": api.get("/audit-chain")["workspace_id"], "checkpoints": signed, "entries": rows}


@audit_app.command("checkpoint")
def audit_checkpoint(
    output: Annotated[Path | None, typer.Option("-o", "--output", help="write it here")] = None,
) -> None:
    """Sign the audit log as it is now, and keep the result outside the platform."""
    try:
        envelope = _connected().post("/audit-chain/checkpoints")
    except ApiError as exc:
        fail(str(exc))
        return
    text = json.dumps(envelope, indent=2) + "\n"
    if output:
        output.write_text(text)
        typer.echo(f"wrote {output}", err=True)
    else:
        typer.echo(text, nl=False)


@audit_app.command("export")
def audit_export(
    output: Annotated[Path, typer.Option("-o", "--output", help="write the log here")],
) -> None:
    """Save the whole audit log with its chain and checkpoints, to check it later or elsewhere."""
    try:
        doc = _audit_log(_connected())
    except ApiError as exc:
        fail(str(exc))
        return
    output.write_text(json.dumps(doc) + "\n")
    typer.echo(f"wrote {output} ({len(doc['entries'])} entries)", err=True)


@audit_app.command("verify")
def audit_verify(
    file: Annotated[Path | None, typer.Argument(help="a saved log (default: the platform's, now)")] = None,
    checkpoint: Annotated[
        list[Path] | None, typer.Option(help="a checkpoint you kept yourself (repeatable)")
    ] = None,
    key: Annotated[
        list[str] | None, typer.Option(help="a trusted key, id=base64 public key (repeatable)")
    ] = None,
) -> None:
    """Compute the audit log's chain here, without trusting the platform's own answer. Exit 0 when
    nothing was changed, 1 when something was, 4 when a checkpoint was signed with a key you did not
    give or the log is empty. A checkpoint of your own also shows a log that was computed anew or cut off."""
    from agentrel_guardrails import attestation as att
    from agentrel_guardrails import audit_chain

    try:
        keys = att.parse_keys(",".join(key or []))
        own = [json.loads(p.read_text()) for p in checkpoint or []]
        if own and not keys:
            fail("a checkpoint needs the key it was signed with: --key id=public key")
        doc = json.loads(file.read_text()) if file else _audit_log(_connected())
        entries = [audit_chain.Entry(e["seq"], e["hash"], e["payload"]) for e in doc["entries"]]
        workspace, stored = doc["workspace"], doc["checkpoints"]
    except (OSError, ValueError, KeyError, TypeError, ApiError) as exc:
        fail(f"{type(exc).__name__}: {exc}" if isinstance(exc, KeyError | TypeError) else str(exc))
        return
    r = audit_chain.verify(entries, [*own, *(stored if keys else [])], keys, workspace)
    lines = [f"{r.status}: {r.entries} entries"]
    lines += [f"  {p['message']}" for p in r.problems]
    if r.problem_count > len(r.problems):
        lines.append(f"  and {r.problem_count - len(r.problems)} more")
    if r.status == "empty":
        lines.append("  nothing to check: a log that was deleted whole looks the same (give --checkpoint)")
    if r.unknown_keys:
        lines.append(f"  checkpoints signed with {', '.join(r.unknown_keys)} were not checked: give --key")
    if not keys:
        lines.append("  no signature was checked (no --key): a log computed anew would look the same")
    elif r.signed_seq:
        lines.append(f"  signed up to entry {r.signed_seq} ({r.signed_at})")
    elif not r.problem_count:
        lines.append("  no checkpoint: a log computed anew would look the same")
    out(
        {
            "status": r.status,
            "entries": r.entries,
            "head": r.head,
            "signed_seq": r.signed_seq,
            "problems": r.problems,
            "problem_count": r.problem_count,
            "unknown_keys": r.unknown_keys,
        },
        "\n".join(lines),
    )
    raise typer.Exit(
        {"broken": EXIT_BLOCK, "incomplete": EXIT_INCONCLUSIVE, "empty": EXIT_INCONCLUSIVE}.get(
            r.status, EXIT_PASS
        )
    )


if __name__ == "__main__":
    sys.exit(app())
