"""agentrel-model-proxy --upstream https://api.openai.com/v1 --platform http://localhost:8000
                     [--host 127.0.0.1 --port 8400]

Keys come from the environment, never from a flag (a process list shows flags):

    AGENTREL_MODEL_PROXY_KEY   the platform key of this proxy (API keys, "model proxy of an agent")
    MODEL_PROXY_UPSTREAM_KEY   optional: the provider's key, so that the agent need not have it
    MODEL_PROXY_AGENT_KEY      with it: what the agent sends as its API key instead
"""

import argparse
import logging
import os
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentrel-model-proxy", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--upstream", required=True, help="the provider's base URL")
    parser.add_argument("--platform", required=True, help="the platform's URL")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8400)
    args = parser.parse_args(argv)

    import uvicorn

    from agentrel_model_proxy.app import Config, create_app
    from agentrel_model_proxy.recorder import Recorder

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # httpx logs every URL it calls, query string included
    logging.getLogger("httpx").setLevel(logging.WARNING)
    key = os.environ.get("AGENTREL_MODEL_PROXY_KEY")
    if not key:
        print("cannot start: set AGENTREL_MODEL_PROXY_KEY", file=sys.stderr)
        return 2
    try:
        config = Config(
            args.upstream,
            upstream_key=os.environ.get("MODEL_PROXY_UPSTREAM_KEY") or None,
            agent_key=os.environ.get("MODEL_PROXY_AGENT_KEY") or None,
        )
    except ValueError as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2
    app = create_app(config, Recorder(args.platform, key, holds_key=config.upstream_key is not None))
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
