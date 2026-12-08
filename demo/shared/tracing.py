from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from time import perf_counter
from uuid import uuid4

from shared.telemetry import Exporter


def context_id(value: str | None) -> str | None:
    return value if value and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else None


@dataclass
class Span:
    exporter: Exporter
    trace_id: str
    operation: str
    parent_id: str | None
    target: str | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    start: float = field(default_factory=perf_counter)
    attributes: dict = field(default_factory=dict)

    def finish(self, failed: bool) -> float:
        duration = round((perf_counter() - self.start) * 1000, 3)
        self.exporter.emit(
            "trace", self.trace_id, span_id=self.id, parent_span_id=self.parent_id,
            operation=self.operation, target_service=self.target, duration_ms=duration,
            status="ERROR" if failed else "OK", attributes=self.attributes.copy(),
        )
        return duration

    @contextmanager
    def child(self, operation: str, target: str):
        span = Span(self.exporter, self.trace_id, operation, self.id, target)
        try:
            yield span
        except BaseException as exc:
            span.attributes.setdefault("error_type", type(exc).__name__)
            span.finish(True)
            raise
        else:
            span.finish(span.attributes.get("status_code", 200) >= 400)

    def log(self, level: str, message: str, **attributes):
        self.exporter.emit("log", self.trace_id, level=level, message=message, attributes=attributes)
