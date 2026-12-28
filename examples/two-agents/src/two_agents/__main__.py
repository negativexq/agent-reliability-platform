"""Starts the programs of the example, each a process of its own. Ctrl-C stops all of them.

uv run --env-file .env python -m two_agents            every version of the support agent
uv run --env-file .env python -m two_agents 1.0.0      only this one
"""

import os
import signal
import subprocess
import sys

VERSIONS = {
    "1.0.0": 8110,
    "1.1.0": 8111,
    "1.2.0": 8112,
    "1.3.0": 8113,
    "1.4.0": 8114,
    "1.5.0": 8115,
    "1.6.0": 8116,
}


def main() -> None:
    wanted = sys.argv[1:] or list(VERSIONS)
    if unknown := set(wanted) - set(VERSIONS):
        raise SystemExit(f"unknown version {', '.join(sorted(unknown))}; there are {', '.join(VERSIONS)}")
    programs = [("two_agents.refunds:app", 8119, "")]
    programs += [("two_agents.support:app", VERSIONS[v], v) for v in wanted]
    if not os.environ.get("LLM_BASE_URL"):
        programs.append(("two_agents.scripted_model:app", 8120, ""))
    running = [
        subprocess.Popen(  # noqa: S603 - this example's own programs
            [sys.executable, "-m", "uvicorn", app, "--port", str(port), "--log-level", "warning"],
            env={**os.environ, "SUPPORT_AGENT_VERSION": version},
        )
        for app, port, version in programs
    ]
    for app, port, version in programs:
        print(f"http://localhost:{port}  {app.split(':')[0]} {version}", flush=True)

    def stop(*_: object) -> None:
        for p in running:
            p.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for p in running:
        p.wait()


if __name__ == "__main__":
    main()
