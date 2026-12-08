"""Replay recorded JSONL telemetry through the normal ingestion pipeline.

Timestamps are rebased to "now" (relative spacing preserved, optionally sped up), and ids /
trace ids get a per-run suffix so the same dataset can be replayed repeatedly without being
dropped as duplicates. Only files inside the data directory can be replayed."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import collector
from config import DATA_DIR, ROOT_DIR

# Person 3's recorded datasets (demo/recordings/*.jsonl) are replayable too, read-only.
DEMO_RECORDINGS_DIR = (ROOT_DIR / "demo" / "recordings").resolve()
DEMO_PREFIX = "demo/recordings/"
from timeutil import to_epoch, to_iso

log = logging.getLogger("sherlog.replay")


def list_datasets() -> List[Dict[str, Any]]:
    out = []
    if DATA_DIR.exists():
        for p in sorted(DATA_DIR.glob("*.jsonl")):
            out.append({"name": p.name, "size_bytes": p.stat().st_size})
    if DEMO_RECORDINGS_DIR.exists():
        for p in sorted(DEMO_RECORDINGS_DIR.glob("*.jsonl")):
            out.append({"name": DEMO_PREFIX + p.name, "size_bytes": p.stat().st_size})
    return out


def _resolve(name: str) -> Path:
    """Only bare .jsonl file names inside data/ or demo/recordings/ are allowed."""
    base, rest = DATA_DIR, name
    if name.startswith(DEMO_PREFIX):
        base, rest = DEMO_RECORDINGS_DIR, name[len(DEMO_PREFIX):]
    candidate = (base / Path(rest).name).resolve()
    if Path(rest).name != rest or candidate.parent != base or candidate.suffix != ".jsonl" or not candidate.exists():
        raise FileNotFoundError(f"dataset '{name}' not found (expected a .jsonl file in data/ or demo/recordings/)")
    return candidate


def load(name: str) -> List[Dict[str, Any]]:
    records = []
    with open(_resolve(name)) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    records.sort(key=lambda r: to_epoch(r.get("timestamp")) or 0)
    return records


class ReplayManager:
    def __init__(self) -> None:
        self.task: Optional[asyncio.Task] = None
        self.state: Dict[str, Any] = {"running": False}
        self.last_active_epoch: Optional[float] = None
        self.run_no = 0

    def status(self) -> Dict[str, Any]:
        return dict(self.state)

    def is_running(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, dataset: str, speed: float = 1.0, rebase: bool = True) -> Dict[str, Any]:
        if self.is_running():
            raise RuntimeError("a replay is already running; stop it first")
        records = await asyncio.to_thread(load, dataset)
        if not records:
            raise ValueError("dataset is empty")
        speed = max(0.1, min(float(speed), 50.0))
        self.run_no += 1
        suffix = f"r{int(time.time())}{self.run_no}"
        t0 = to_epoch(records[0].get("timestamp")) or time.time()
        span = (to_epoch(records[-1].get("timestamp")) or t0) - t0
        self.state = {
            "running": True, "dataset": dataset, "speed": speed, "rebase_timestamps": rebase,
            "total": len(records), "sent": 0, "rejected": 0, "started_at": to_iso(time.time()),
            "expected_duration_s": round(span / speed, 1), "finished_at": None, "error": None,
        }
        self.task = asyncio.create_task(self._run(records, t0, speed, rebase, suffix))
        return self.status()

    async def _run(self, records: List[Dict[str, Any]], t0: float, speed: float, rebase: bool, suffix: str) -> None:
        start_wall = time.time()
        i = 0
        try:
            while i < len(records):
                elapsed = (time.time() - start_wall) * speed
                batch = []
                while i < len(records) and ((to_epoch(records[i].get("timestamp")) or t0) - t0) <= elapsed:
                    r = dict(records[i])
                    if rebase:
                        orig = to_epoch(r.get("timestamp")) or t0
                        r["timestamp"] = to_iso(start_wall + (orig - t0) / speed)
                        if r.get("id"):
                            r["id"] = f"{r['id']}-{suffix}"
                        if r.get("trace_id"):
                            r["trace_id"] = f"{r['trace_id']}-{suffix}"
                    batch.append(r)
                    i += 1
                if batch:
                    res = await asyncio.to_thread(collector.ingest, batch)
                    self.state["sent"] += res["accepted"] + res["duplicates"]
                    self.state["rejected"] += len(res["rejected"])
                    self.last_active_epoch = time.time()
                await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            self.state["error"] = "stopped"
        except Exception as e:
            self.state["error"] = str(e)
            log.exception("replay failed")
        finally:
            self.state["running"] = False
            self.state["finished_at"] = to_iso(time.time())
            self.last_active_epoch = time.time()

    async def stop(self) -> Dict[str, Any]:
        if self.is_running():
            self.task.cancel()
            try:
                await self.task
            except BaseException:
                pass
        return self.status()


manager = ReplayManager()
