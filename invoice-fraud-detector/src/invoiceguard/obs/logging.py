"""Structured JSON logging with a masking filter."""
from __future__ import annotations

import json
import logging as _logging
import sys
from datetime import datetime, timezone

from ..security.masking import MaskingFilter


class JsonFormatter(_logging.Formatter):
    def format(self, record: _logging.LogRecord) -> str:
        d = {"ts": datetime.now(timezone.utc).isoformat(), "level": record.levelname,
             "logger": record.name, "msg": record.getMessage()}
        if record.exc_info:
            d["exc"] = self.formatException(record.exc_info)
        return json.dumps(d)


def setup_logging(level: str = "INFO") -> None:
    h = _logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    h.addFilter(MaskingFilter())
    root = _logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
