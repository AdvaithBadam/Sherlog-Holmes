from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

from shared.config import Gateway
from shared.middleware import application


@asynccontextmanager
async def lifespan(app: FastAPI):
    config = Gateway.from_env()
    app.state.targets = {
        "/orders": ("order-service", config.order_url),
        "/users": ("user-service", config.user_url),
        "/auth": ("auth-service", config.auth_url),
    }
    async with httpx.AsyncClient(timeout=config.downstream_timeout, trust_env=False) as client:
        app.state.client = client
        yield


app = application("gateway", lifespan)


@app.get("/health")
async def health():
    return {"service": "gateway", "live": True}


@app.get("/orders")
@app.get("/users")
@app.post("/auth")
async def forward(request: Request):
    path = request.url.path
    target, base_url = app.state.targets[path]
    root = request.state.span
    root.attributes["target_service"] = target
    try:
        with root.child("downstream_http", target) as call:
            result = await app.state.client.request(
                request.method, str(base_url).rstrip("/") + path,
                headers={"X-Trace-ID": call.trace_id, "X-Parent-Span-ID": call.id},
            )
            call.attributes.update(method=request.method, route=path, status_code=result.status_code)
            root.attributes["downstream_status_code"] = result.status_code
    except httpx.TimeoutException:
        raise HTTPException(504, "Downstream request timed out")
    except httpx.RequestError:
        raise HTTPException(502, "Downstream service unreachable")
    if result.status_code >= 500:
        raise HTTPException(502, "Downstream service failed")
    return Response(result.content, status_code=result.status_code, media_type="application/json")
