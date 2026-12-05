"""OpenTelemetry tracing. Spans always go to the local `spans` table (powers the console's
trace view) and, when OTEL_EXPORTER_OTLP_ENDPOINT is set, to an OTLP collector
(-> Langfuse or any backend). Span attributes are masked before export."""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Status, StatusCode

from ..db.database import Database
from ..security.masking import mask_obj

log = logging.getLogger("invoiceguard.tracing")
_state: dict[str, Any] = {"provider": None, "exporter": None}


class SQLiteSpanExporter(SpanExporter):
    def __init__(self, db: Database | None):
        self.db = db

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if self.db is None:
            return SpanExportResult.SUCCESS
        try:
            with self.db.tx() as c:
                for s in spans:
                    attrs = mask_obj(dict(s.attributes or {}))
                    ctx = s.get_span_context()
                    c.execute(
                        "INSERT OR REPLACE INTO spans(span_id, trace_id, parent_id, name, start_ns, end_ns, status, invoice_id, attrs_json) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (format(ctx.span_id, "016x"), format(ctx.trace_id, "032x"),
                         format(s.parent.span_id, "016x") if s.parent else None, s.name, s.start_time, s.end_time,
                         s.status.status_code.name, str(attrs.get("invoice_id")) if attrs.get("invoice_id") else None,
                         json.dumps(attrs, default=str)))
            return SpanExportResult.SUCCESS
        except Exception:  # tracing must never break the pipeline
            log.exception("span export failed")
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        pass


def init_tracing(db: Database | None, otlp_endpoint: str | None = None) -> None:
    """Idempotent; later calls just re-point the SQLite exporter at the new DB."""
    if _state["provider"] is None:
        provider = TracerProvider(resource=Resource.create({"service.name": "invoiceguard"}))
        exp = SQLiteSpanExporter(db)
        provider.add_span_processor(SimpleSpanProcessor(exp))
        if otlp_endpoint:
            try:
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
                from opentelemetry.sdk.trace.export import BatchSpanProcessor
                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint.rstrip("/") + "/v1/traces")))
            except Exception:
                log.exception("OTLP exporter unavailable")
        _state.update(provider=provider, exporter=exp)
    else:
        _state["exporter"].db = db


def _tracer() -> trace.Tracer:
    prov = _state["provider"]
    return prov.get_tracer("invoiceguard") if prov else trace.get_tracer("invoiceguard")


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[trace.Span]:
    """Start a span; exceptions are recorded and re-raised."""
    with _tracer().start_as_current_span(name) as sp:
        for k, v in attrs.items():
            if v is not None:
                sp.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))
        try:
            yield sp
        except BaseException as e:
            sp.set_status(Status(StatusCode.ERROR, str(e)[:200]))
            sp.record_exception(e)
            raise
