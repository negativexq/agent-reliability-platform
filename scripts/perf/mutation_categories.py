"""What one mutation score hides: the total of each demo suite next to its scores per category.

    AGENTREL_API_KEY=... uv run python scripts/perf/mutation_categories.py \
        --json scripts/perf/results/mutation-categories.json

Needs a running platform with the demo set up (`make dev`, `uv run agentrel demo-setup`). Runs
each suite on a version that passes it, mutates the recorded traces with every operator, and
reads `summary.by_category`. No thresholds are assumed: the report lists, for each suite, the
categories that score lower than its total.
"""

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

SUITES = [("cs-regression", "2.0.1"), ("cs-chaos", "3.0.0"), ("cs-security", "4.0.0")]


class Platform:
    def __init__(self, url: str, key: str) -> None:
        self.http = httpx.Client(
            base_url=f"{url}/api/v1", headers={"Authorization": f"Bearer {key}"}, timeout=60
        )

    def get(self, path: str) -> Any:
        r = self.http.get(path)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, body: dict[str, Any]) -> Any:
        r = self.http.post(path, json=body)
        if r.is_error:
            raise SystemExit(f"{path}: {r.status_code} {r.text[:400]}")
        return r.json()

    def finished(self, path: str, seconds: float = 300) -> dict[str, Any]:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            d = self.get(path)
            if d["status"] in ("completed", "failed", "cancelled"):
                return d
            time.sleep(0.5)
        raise SystemExit(f"{path} did not finish")

    def items(self, path: str) -> list[dict[str, Any]]:
        d = self.get(path)
        return d["items"] if isinstance(d, dict) else d


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    api = Platform(a.url, os.environ["AGENTREL_API_KEY"])
    agent = next(x for x in api.items("/agents") if x["slug"] == "customer-service")
    versions = {v["version"]: v["id"] for v in api.get(f"/agents/{agent['id']}")["versions"]}
    suites = {s["slug"]: s["id"] for s in api.items("/test-suites")}
    rows = []
    for slug, version in SUITES:
        run = api.post("/evaluation-runs", {"suite_id": suites[slug], "agent_version_id": versions[version]})
        run = api.finished(f"/evaluation-runs/{run['id']}")
        m = api.post(
            "/mutation-runs", {"kind": "trace", "source_run_id": run["id"], "name": f"categories: {slug}"}
        )
        s = api.finished(f"/mutation-runs/{m['id']}")["summary"]
        cats = {
            c: {"killed": v.get("KILLED", 0), "survived": v.get("SURVIVED", 0), "score": v["score"]}
            for c, v in s["by_category"].items()
        }
        lower = {c: v["score"] for c, v in cats.items() if v["score"] is not None and v["score"] < s["score"]}
        rows.append(
            {"suite": slug, "version": version, "score": s["score"], "categories": cats, "below_total": lower}
        )
        print(json.dumps(rows[-1]), flush=True)
    if a.json:
        report = {"measured_at": time.strftime("%Y-%m-%d"), "suites": rows}
        a.json.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
