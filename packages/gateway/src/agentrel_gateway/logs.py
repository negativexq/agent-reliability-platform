"""One JSON object for each log line, for a collector that reads them (`logs: json`)."""

import json
import logging
import sys
from datetime import UTC, datetime

FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class Json(logging.Formatter):
    def __init__(self, gateway_id: str):
        super().__init__()
        self.gateway_id = gateway_id

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "gateway_id": self.gateway_id,
        }
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False)


def configure(kind: str, gateway_id: str) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(Json(gateway_id) if kind == "json" else logging.Formatter(FORMAT))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for library in ("httpx", "httpx2", "httpcore"):
        # they write a line for each request with its whole address, which can hold what a tool was asked
        logging.getLogger(library).setLevel(logging.WARNING)
