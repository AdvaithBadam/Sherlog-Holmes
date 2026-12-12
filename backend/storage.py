"""SQLite storage for telemetry, incidents, investigations and human reviews.

A single connection guarded by a lock keeps things simple and safe for the FastAPI threadpool
and the background detector. Telemetry records are stored with a few indexed columns plus the
full normalized record as JSON (`payload`)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from config import settings

StrOrList = Optional[Union[str, Sequence[str]]]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    ts TEXT NOT NULL,
    ts_epoch REAL NOT NULL,
    service TEXT NOT NULL,
    trace_id TEXT,
    span_id TEXT,
    parent_span_id TEXT,
    name TEXT,
    level TEXT,
    status TEXT,
    target_service TEXT,
    value REAL,
    duration_ms REAL,
    message TEXT,
    payload TEXT NOT NULL,
    ingested_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tel_service_ts ON telemetry(service, ts_epoch);
CREATE INDEX IF NOT EXISTS idx_tel_type_ts ON telemetry(type, ts_epoch);
CREATE INDEX IF NOT EXISTS idx_tel_trace ON telemetry(trace_id);
CREATE INDEX IF NOT EXISTS idx_tel_target_ts ON telemetry(target_service, ts_epoch);
CREATE INDEX IF NOT EXISTS idx_tel_ts ON telemetry(ts_epoch);
CREATE INDEX IF NOT EXISTS idx_tel_span ON telemetry(span_id);

CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    status TEXT NOT NULL,
    detected_epoch REAL NOT NULL,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS investigations (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    started_epoch REAL NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inv_incident ON investigations(incident_id, started_epoch);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL,
    created_epoch REAL NOT NULL,
    data TEXT NOT NULL
);
"""


def _as_list(v: StrOrList) -> Optional[List[str]]:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, str):
        return [s for s in (x.strip() for x in v.split(",")) if s]
    return [str(x) for x in v]


class Storage:
    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or settings.db_path
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
        self.last_ingest_epoch: Optional[float] = None
        self.last_record_epoch: Optional[float] = None

    # ------------------------------------------------------------------ telemetry
    def insert_telemetry(self, records: Iterable[Dict[str, Any]]) -> Tuple[int, int]:
        """Insert normalized records. Returns (inserted, duplicates)."""
        rows = []
        now = time.time()
        for r in records:
            rows.append(
                (
                    r["id"],
                    r["type"],
                    r["timestamp"],
                    r["ts_epoch"],
                    r["service"],
                    r.get("trace_id"),
                    r.get("span_id"),
                    r.get("parent_span_id"),
                    r.get("name") if r["type"] == "metric" else r.get("operation"),
                    r.get("level"),
                    r.get("status"),
                    r.get("target_service"),
                    r.get("value"),
                    r.get("duration_ms"),
                    r.get("message"),
                    json.dumps(r, default=str),
                    now,
                )
            )
        if not rows:
            return 0, 0
        with self._lock:
            before = self._conn.total_changes
            self._conn.execute("BEGIN")
            self._conn.executemany(
                "INSERT OR IGNORE INTO telemetry (id,type,ts,ts_epoch,service,trace_id,span_id,parent_span_id,"
                "name,level,status,target_service,value,duration_ms,message,payload,ingested_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            self._conn.execute("COMMIT")
            inserted = self._conn.total_changes - before
        self.last_ingest_epoch = now
        newest = max(r["ts_epoch"] for r in records) if rows else None
        if newest is not None and (self.last_record_epoch is None or newest > self.last_record_epoch):
            self.last_record_epoch = newest
        return inserted, len(rows) - inserted

    def query_telemetry(
        self,
        service: StrOrList = None,
        types: StrOrList = None,
        start: Optional[float] = None,
        end: Optional[float] = None,
        trace_id: Optional[str] = None,
        name: Optional[str] = None,
        level: Optional[str] = None,
        status: Optional[str] = None,
        target_service: StrOrList = None,
        service_or_target: StrOrList = None,
        contains: Optional[str] = None,
        ids: Optional[Sequence[str]] = None,
        limit: Optional[int] = 1000,
        offset: int = 0,
        newest_first: bool = False,
    ) -> List[Dict[str, Any]]:
        where, params = [], []  # type: List[str], List[Any]

        def _in(col: str, values: Optional[List[str]]) -> None:
            if values:
                where.append(f"{col} IN ({','.join('?' * len(values))})")
                params.extend(values)

        _in("service", _as_list(service))
        _in("type", _as_list(types))
        _in("target_service", _as_list(target_service))
        sot = _as_list(service_or_target)
        if sot:
            ph = ",".join("?" * len(sot))
            where.append(f"(service IN ({ph}) OR target_service IN ({ph}))")
            params.extend(sot + sot)
        if ids is not None:
            ids = list(ids)
            if not ids:
                return []
            _in("id", ids)
        if start is not None:
            where.append("ts_epoch >= ?")
            params.append(start)
        if end is not None:
            where.append("ts_epoch <= ?")
            params.append(end)
        if trace_id:
            where.append("trace_id = ?")
            params.append(trace_id)
        if name:
            where.append("name = ?")
            params.append(name)
        if level:
            levels = _as_list(level.upper())
            _in("UPPER(level)", levels)
        if status:
            where.append("UPPER(status) = ?")
            params.append(status.upper())
        if contains:
            where.append("(message LIKE ? OR payload LIKE ?)")
            params.extend([f"%{contains}%", f"%{contains}%"])
        sql = "SELECT payload FROM telemetry"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts_epoch " + ("DESC" if newest_first else "ASC")
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    # Lightweight column-only reads (no JSON parsing) for stats / detection / charts.
    def span_rows(self, start: float, end: float) -> List[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT ts_epoch, service, target_service, status, duration_ms, id, trace_id, name "
                "FROM telemetry WHERE type='trace' AND ts_epoch >= ? AND ts_epoch <= ? ORDER BY ts_epoch ASC",
                (start, end),
            ).fetchall()

    def metric_rows(self, start: float, end: float, name: Optional[str] = None) -> List[sqlite3.Row]:
        sql = "SELECT ts_epoch, service, name, value, id FROM telemetry WHERE type='metric' AND ts_epoch >= ? AND ts_epoch <= ?"
        params: List[Any] = [start, end]
        if name:
            sql += " AND name = ?"
            params.append(name)
        sql += " ORDER BY ts_epoch ASC"
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def log_rows(self, start: float, end: float, min_level: Sequence[str] = ("ERROR", "WARN", "FATAL", "CRITICAL")) -> List[sqlite3.Row]:
        ph = ",".join("?" * len(min_level))
        with self._lock:
            return self._conn.execute(
                f"SELECT ts_epoch, service, UPPER(level) AS level, id, message FROM telemetry WHERE type='log' "
                f"AND ts_epoch >= ? AND ts_epoch <= ? AND UPPER(level) IN ({ph}) ORDER BY ts_epoch ASC",
                [start, end, *min_level],
            ).fetchall()

    def get_telemetry(self, record_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT payload FROM telemetry WHERE id = ?", (record_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def get_many(self, ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        ids = [i for i in dict.fromkeys(ids) if isinstance(i, str)]
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            for r in self.query_telemetry(ids=chunk, limit=None):
                out[r["id"]] = r
        return out

    def count_telemetry(self, start: Optional[float] = None, end: Optional[float] = None) -> Dict[str, int]:
        where, params = [], []  # type: List[str], List[Any]
        if start is not None:
            where.append("ts_epoch >= ?")
            params.append(start)
        if end is not None:
            where.append("ts_epoch <= ?")
            params.append(end)
        sql = "SELECT type, COUNT(*) c FROM telemetry"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY type"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        counts = {"log": 0, "metric": 0, "trace": 0}
        for r in rows:
            counts[r["type"]] = r["c"]
        counts["total"] = sum(counts.values())
        return counts

    def distinct_services(self) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT service FROM telemetry UNION SELECT DISTINCT target_service FROM telemetry "
                "WHERE target_service IS NOT NULL"
            ).fetchall()
        return [r[0] for r in rows if r[0]]

    def observed_edges(self, since: Optional[float] = None) -> List[Tuple[str, str]]:
        sql = (
            "SELECT DISTINCT service, target_service FROM telemetry WHERE type='trace' "
            "AND target_service IS NOT NULL AND target_service != service"
        )
        params: List[Any] = []
        if since is not None:
            sql += " AND ts_epoch >= ?"
            params.append(since)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        edges = {(r[0], r[1]) for r in rows}
        # Parent/child spans that cross service boundaries.
        sql2 = (
            "SELECT DISTINCT p.service, c.service FROM telemetry c JOIN telemetry p "
            "ON c.parent_span_id = p.span_id AND c.trace_id = p.trace_id "
            "WHERE c.type='trace' AND p.type='trace' AND c.service != p.service"
        )
        params2: List[Any] = []
        if since is not None:
            sql2 += " AND c.ts_epoch >= ?"
            params2.append(since)
        with self._lock:
            rows2 = self._conn.execute(sql2, params2).fetchall()
        edges |= {(r[0], r[1]) for r in rows2}
        return sorted(edges)

    def prune(self, now: Optional[float] = None) -> int:
        now = now or time.time()
        cutoff = now - settings.retention_minutes * 60
        with self._lock:
            before = self._conn.total_changes
            self._conn.execute("DELETE FROM telemetry WHERE ts_epoch < ?", (cutoff,))
            (count,) = self._conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()
            if count > settings.max_records:
                excess = count - settings.max_records
                self._conn.execute(
                    "DELETE FROM telemetry WHERE id IN (SELECT id FROM telemetry ORDER BY ts_epoch ASC LIMIT ?)",
                    (excess,),
                )
            return self._conn.total_changes - before

    # ------------------------------------------------------------------ incidents
    def next_incident_seq(self) -> int:
        with self._lock:
            (seq,) = self._conn.execute("SELECT COALESCE(MAX(seq), 0) FROM incidents").fetchone()
        return int(seq) + 1

    def save_incident(self, incident: Dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO incidents (id, seq, status, detected_epoch, data) VALUES (?,?,?,?,?)",
                (incident["id"], incident["seq"], incident["status"], incident["detected_epoch"], json.dumps(incident)),
            )

    def get_incident(self, incident_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT data FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def list_incidents(self, limit: int = 50, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql = "SELECT data FROM incidents"
        params: List[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [json.loads(r["data"]) for r in rows]

    # ------------------------------------------------------------------ investigations
    def save_investigation(self, inv: Dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO investigations (id, incident_id, started_epoch, data) VALUES (?,?,?,?)",
                (inv["id"], inv["incident_id"], inv["started_epoch"], json.dumps(inv, default=str)),
            )

    def latest_investigation(self, incident_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT data FROM investigations WHERE incident_id = ? ORDER BY started_epoch DESC LIMIT 1",
                (incident_id,),
            ).fetchone()
        return json.loads(row["data"]) if row else None

    def completed_investigation(self, incident_id: str, investigation_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data FROM investigations WHERE incident_id = ? ORDER BY started_epoch DESC, rowid DESC",
                (incident_id,),
            ).fetchall()
        for row in rows:
            inv = json.loads(row["data"])
            if inv.get("status") == "completed" and (investigation_id is None or inv["id"] == investigation_id):
                return inv
        return None

    # ------------------------------------------------------------------ reviews
    def add_review(self, incident_id: str, review: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reviews (incident_id, created_epoch, data) VALUES (?,?,?)",
                (incident_id, time.time(), json.dumps(review)),
            )
            review = dict(review, id=cur.lastrowid)
        return review

    def list_reviews(self, incident_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, data FROM reviews WHERE incident_id = ? ORDER BY created_epoch ASC", (incident_id,)
            ).fetchall()
        return [dict(json.loads(r["data"]), id=r["id"]) for r in rows]

    # ------------------------------------------------------------------ admin
    def reset(self) -> None:
        with self._lock:
            self._conn.executescript(
                "DELETE FROM telemetry; DELETE FROM incidents; DELETE FROM investigations; DELETE FROM reviews;"
            )
        self.last_ingest_epoch = None
        self.last_record_epoch = None


_storage: Optional[Storage] = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        _storage = Storage()
    return _storage


def set_storage(storage: Storage) -> None:
    """Used by tests to swap in an in-memory database."""
    global _storage
    _storage = storage
