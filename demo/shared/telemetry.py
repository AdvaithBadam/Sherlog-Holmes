import asyncio
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
from pydantic import Field, HttpUrl

from shared.config import Settings


LOGGER = logging.getLogger("uvicorn.error")
POOL = "postgresql-pool"


class ExportSettings(Settings):
    recordings_dir: Path = Path("recordings")
    telemetry_http_enabled: bool = True
    telemetry_endpoint: HttpUrl = HttpUrl("http://host.docker.internal:8000/telemetry")
    telemetry_queue_size: int = Field(default=1024, ge=1, le=65536)


def record(kind: str, service: str, trace_id: str | None, fields: dict) -> dict:
    """Wire-format adapter shared by disk and HTTP sinks."""
    return {
        "id": str(uuid4()), "type": kind,
        "timestamp": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "service": service, "trace_id": trace_id, **fields,
    }


class Exporter:
    def __init__(self, service: str, config: ExportSettings):
        self.service = service
        self.config = config
        self.local = asyncio.Queue(config.telemetry_queue_size)
        self.http = asyncio.Queue(config.telemetry_queue_size)
        self.dropped = Counter()
        self.next_report = {}

    def drop(self, sink: str, count: int = 1):
        self.dropped[sink] += count
        if monotonic() >= self.next_report.get(sink, 0):
            LOGGER.warning("%s dropped %d records in total", sink, self.dropped[sink])
            self.next_report[sink] = monotonic() + 10

    def emit(self, kind: str, trace_id: str | None = None, *, service: str | None = None, **fields):
        event = record(kind, service or self.service, trace_id, fields)
        self.enqueue("jsonl", self.local, event)
        if self.config.telemetry_http_enabled:
            self.enqueue("http", self.http, event)

    def enqueue(self, name: str, queue: asyncio.Queue, event: dict):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            self.drop(name)

    def append(self, batch: list[dict]) -> int:
        dropped = 0
        lines = defaultdict(list)
        for event in batch:
            lines[event["service"]].append(json.dumps(event, separators=(",", ":")) + "\n")
        for service, group in lines.items():
            path = self.config.recordings_dir / f"{service}.jsonl"
            try:
                with path.open("a", encoding="utf-8") as output:
                    output.writelines(group)
            except OSError:
                dropped += len(group)
        return dropped

    async def write_local(self):
        while True:
            batch = [await self.local.get()]
            while len(batch) < 128 and not self.local.empty():
                batch.append(self.local.get_nowait())
            try:
                dropped = await asyncio.to_thread(self.append, batch)
                if dropped:
                    self.drop("jsonl", dropped)
            finally:
                for _ in batch:
                    self.local.task_done()

    async def send_http(self, client: httpx.AsyncClient):
        retry_after = 0
        while True:
            event = await self.http.get()
            try:
                if monotonic() < retry_after:
                    self.drop("http")
                else:
                    response = await client.post(str(self.config.telemetry_endpoint), json=event)
                    response.raise_for_status()
            except httpx.HTTPError:
                self.drop("http")
                retry_after = monotonic() + 1
            except asyncio.CancelledError:
                self.drop("http")
                raise
            finally:
                self.http.task_done()

    @asynccontextmanager
    async def running(self, *, transport=None):
        self.config.recordings_dir.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(timeout=1, trust_env=False, transport=transport) as client:
            tasks = [asyncio.create_task(self.write_local())]
            if self.config.telemetry_http_enabled:
                tasks.append(asyncio.create_task(self.send_http(client)))
            try:
                yield self
            finally:
                try:
                    await asyncio.wait_for(asyncio.gather(self.local.join(), self.http.join()), 4)
                except TimeoutError:
                    if self.local.qsize():
                        self.drop("jsonl", self.local.qsize())
                    if self.http.qsize():
                        self.drop("http", self.http.qsize())
                    LOGGER.warning("Exporter drain timed out (jsonl=%d http=%d queued)",
                                   self.local.qsize(), self.http.qsize())
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    if self.dropped:
                        LOGGER.warning("Telemetry drops by sink: %s", dict(self.dropped))
