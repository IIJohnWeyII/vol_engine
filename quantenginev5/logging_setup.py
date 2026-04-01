from __future__ import annotations

import json
import sys
import time
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from typing import Any

from loguru import logger


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if is_dataclass(obj):
        return asdict(obj)
    return str(obj)


def setup_logging() -> None:
    logger.remove()

    def _sink(message: Any) -> None:
        record = message.record
        payload = {
            "ts_ms": int(time.time() * 1000),
            "level": record["level"].name,
            "message": record["message"],
        }
        extra = record.get("extra") or {}
        if extra:
            payload["extra"] = extra
        sys.stdout.write(json.dumps(payload, default=_json_default) + "\n")
        sys.stdout.flush()

    logger.add(_sink, level="INFO")

