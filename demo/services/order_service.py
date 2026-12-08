import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import asyncpg
from fastapi import FastAPI, HTTPException, Request

from shared.config import Database
from shared.middleware import application
from shared.telemetry import POOL, Exporter


def pool_counts(pool: asyncpg.Pool) -> dict[str, int]:
    total = pool.get_size()
    idle = pool.get_idle_size()
    return {
        "active_connections": total - idle,
        "idle_connections": idle,
        "total_connections": total,
        "max_connections": pool.get_max_size(),
    }


async def sample_pool(pool: asyncpg.Pool, exporter: Exporter):
    while True:
        counts = pool_counts(pool)
        utilization = 100 * counts["active_connections"] / counts["max_connections"]
        exporter.emit("metric", service=POOL, name="pool_utilization", value=utilization,
                      unit="percent", attributes=counts)
        for name, count in counts.items():
            exporter.emit("metric", service=POOL, name=name, value=count, unit="connections")
        await asyncio.sleep(2)


class FaultController:
    def __init__(self, pool: asyncpg.Pool, timeout: float):
        self.pool = pool
        self.timeout = timeout
        self.lock = asyncio.Lock()
        self.held = []

    def status(self):
        return {"active": bool(self.held), "held_connections": len(self.held)}

    async def release(self, connections: list):
        # asyncpg resets each connection or terminates it if resetting fails.
        results = await asyncio.gather(
            *(self.pool.release(conn, timeout=self.timeout) for conn in connections),
            return_exceptions=True,
        )
        connections.clear()
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def inject(self):
        async with self.lock:
            if not self.held:
                pending = []
                try:
                    async with asyncio.timeout(self.timeout):
                        for _ in range(self.pool.get_max_size()):
                            pending.append(await self.pool.acquire(timeout=self.timeout))
                except BaseException:
                    await self.release(pending)
                    raise
                self.held = pending
            return self.status()

    async def reset(self):
        async with self.lock:
            await self.release(self.held)
            return self.status()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Database.from_env()
    pool = await asyncpg.create_pool(
        host=settings.postgres_host, port=settings.postgres_port,
        database=settings.postgres_db, user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        min_size=settings.pool_min_size, max_size=settings.pool_max_size,
        timeout=5, command_timeout=5,
    )
    app.state.pool = pool
    app.state.timeout = settings.pool_acquire_timeout
    app.state.fault = FaultController(pool, settings.pool_acquire_timeout)
    try:
        await pool.execute(Path(__file__).with_name("orders.sql").read_text())
        sampler = asyncio.create_task(sample_pool(pool, app.state.exporter))
        try:
            yield
        finally:
            sampler.cancel()
            with suppress(asyncio.CancelledError):
                await sampler
    finally:
        try:
            await app.state.fault.reset()
        finally:
            await asyncio.wait_for(pool.close(), timeout=8)


app = application("order-service", lifespan)


@app.get("/health")
async def health():
    pool = app.state.pool
    try:
        async with pool.acquire(timeout=0.2) as conn:
            ready = await conn.fetchval("SELECT 1", timeout=0.3) == 1
    except (TimeoutError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
        ready = False
    return {"service": "order-service", "live": True, "ready": ready}


@app.get("/orders")
async def orders(request: Request):
    pool = app.state.pool
    span = request.state.span
    try:
        with span.child("acquire_db_connection", POOL):
            conn = await pool.acquire(timeout=app.state.timeout)
    except TimeoutError as exc:
        span.log("ERROR", "Database connection acquisition timed out",
                 error_type=type(exc).__name__, **pool_counts(pool))
        raise HTTPException(503, "Database connection acquisition timed out")
    except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
        span.log("ERROR", "Database connection acquisition failed", error_type=type(exc).__name__)
        raise HTTPException(503, "Database connection unavailable")
    try:
        with span.child("query_orders", POOL):
            rows = await conn.fetch(
                "SELECT id, user_id, product_name, quantity, total_amount, status FROM orders ORDER BY id"
            )
        return [dict(row) for row in rows]
    except (TimeoutError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
        span.log("ERROR", "Database query failed", error_type=type(exc).__name__)
        raise HTTPException(503, "Database query failed")
    finally:
        await pool.release(conn)


@app.get("/fault/status")
async def status():
    async with app.state.fault.lock:
        return app.state.fault.status()


@app.post("/fault/inject")
async def inject():
    try:
        return await app.state.fault.inject()
    except (TimeoutError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
        raise HTTPException(503, "Could not reserve pool connections")


@app.post("/fault/reset")
async def reset():
    return await app.state.fault.reset()
