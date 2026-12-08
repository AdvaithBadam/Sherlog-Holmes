from contextlib import AsyncExitStack, asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request

from shared.telemetry import Exporter, ExportSettings
from shared.tracing import Span, context_id


def application(service: str, resources=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            exporter = Exporter(service, ExportSettings.from_env())
            app.state.exporter = await stack.enter_async_context(exporter.running())
            if resources:
                await stack.enter_async_context(resources(app))
            yield

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def observe(request: Request, call_next):
        trace_id = context_id(request.headers.get("x-trace-id")) or uuid4().hex
        parent = context_id(request.headers.get("x-parent-span-id"))
        if request.url.path not in {"/orders", "/users", "/auth"}:
            response = await call_next(request)
            response.headers["X-Trace-ID"] = trace_id
            return response

        # Only bounded, known route names and methods become evidence.
        method = request.method if request.method in {"GET", "POST"} else "OTHER"
        span = Span(app.state.exporter, trace_id, "handle_request", parent)
        request.state.span = span
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Trace-ID"] = trace_id
            return response
        except Exception as exc:
            span.attributes["error_type"] = type(exc).__name__
            raise
        finally:
            span.attributes.update(method=method, route=request.url.path, status_code=status)
            duration = span.finish(status >= 400)
            for name, value, unit in [("request_latency", duration, "ms"), ("http_status_code", status, "code")]:
                app.state.exporter.emit("metric", trace_id, name=name, value=value, unit=unit,
                                        attributes=span.attributes.copy())
            level = "ERROR" if status >= 500 else "WARNING" if status >= 400 else "INFO"
            span.log(level, "HTTP request completed", **span.attributes)

    return app
