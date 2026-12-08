import asyncio

import httpx
import pytest

from services.gateway import app


@pytest.mark.parametrize(("exception", "expected"), [(httpx.ReadTimeout, 504), (httpx.ConnectError, 502)])
def test_transport_failure(monkeypatch, tmp_path, exception, expected):
    monkeypatch.setenv("TELEMETRY_HTTP_ENABLED", "false")
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path))

    async def fail(request):
        raise exception("test transport failure", request=request)

    async def exercise():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as downstream:
                monkeypatch.setattr(app.state, "client", downstream)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://gateway") as gateway:
                    response = await gateway.get("/orders")
                    assert response.status_code == expected
                    assert response.headers["x-trace-id"]
    asyncio.run(exercise())
