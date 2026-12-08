import asyncio
from datetime import datetime, timedelta
import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from shared.config import Database, Gateway
from shared.telemetry import Exporter, ExportSettings
from shared.tracing import context_id


def test_settings_and_trace_headers():
    with pytest.raises(ValidationError):
        Database(postgres_password="sample", pool_min_size=6, pool_max_size=5)
    with pytest.raises(ValidationError):
        Gateway(downstream_timeout=1)
    assert context_id("abc-123") == "abc-123"
    assert context_id("a" * 65) is None
    assert context_id("line\nbreak") is None


def test_bounded_queues_and_offline_recording(tmp_path):
    async def exercise():
        config = ExportSettings(recordings_dir=tmp_path, telemetry_queue_size=1,
                                telemetry_http_enabled=False)
        exporter = Exporter("gateway", config)
        async with exporter.running():
            for _ in range(4):
                exporter.emit("metric", name="http_status_code", value=200, unit="code")
            assert exporter.local.qsize() == 1
            assert exporter.http.empty()
        assert exporter.dropped == {"jsonl": 3}
        row = json.loads((tmp_path / "gateway.jsonl").read_text())
        assert UUID(row["id"]).version == 4
        assert datetime.fromisoformat(row["timestamp"]).utcoffset() == timedelta(0)

    asyncio.run(exercise())


def test_export_resumes_after_receiver_returns(tmp_path):
    async def exercise():
        received = []

        async def ingest(reader, writer):
            header = (await reader.readuntil(b"\r\n\r\n")).decode()
            assert header.startswith("POST /telemetry HTTP/")
            headers = dict(line.lower().split(": ", 1) for line in header.split("\r\n")[1:] if line)
            assert headers["content-type"] == "application/json"
            received.append(json.loads(await reader.readexactly(int(headers["content-length"]))))
            writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        pending = await asyncio.start_server(ingest, "127.0.0.1", 0, start_serving=False)
        async with pending:
            port = pending.sockets[0].getsockname()[1]
            config = ExportSettings(recordings_dir=tmp_path, telemetry_queue_size=2,
                                    telemetry_endpoint=f"http://127.0.0.1:{port}/telemetry")
            exporter = Exporter("gateway", config)
            async with exporter.running():
                exporter.emit("log", level="INFO", message="first")
                await asyncio.wait_for(exporter.http.join(), 3)
                assert exporter.dropped == {"http": 1}
                await pending.start_serving()
                await asyncio.sleep(1.05)
                exporter.emit("log", level="INFO", message="second")
        rows = [json.loads(line) for line in (tmp_path / "gateway.jsonl").read_text().splitlines()]
        assert [r["message"] for r in rows] == ["first", "second"]
        assert received == [rows[1]]
    asyncio.run(exercise())
