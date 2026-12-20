import json
import logging
from contextvars import ContextVar
from uuid import UUID

from .models import utc_now

trace_ids: ContextVar[tuple[UUID, UUID] | None] = ContextVar(
    "apex_trace_ids", default=None
)


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = {
            "timestamp": utc_now().isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        fields.update(getattr(record, "apex_fields", {}))
        trace = trace_ids.get()
        if trace is not None:
            fields.setdefault("execution_id", str(trace[0]))
            fields.setdefault("agent_id", str(trace[1]))
        return json.dumps(fields, ensure_ascii=False)


def configure_logging() -> None:
    logger = logging.getLogger("apex")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
        logger.propagate = False
    logger.setLevel(logging.INFO)
