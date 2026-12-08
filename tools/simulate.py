#!/usr/bin/env python3
"""Synthetic telemetry generator for Sherlog Holmes (independent of Person 3's demo/).

It emits logs, metrics and traces in the agreed format for gateway, auth-service, user-service,
order-service and postgresql-pool, in three phases: healthy -> fault -> recovery.

Scenarios
  pool_exhaustion  connection pool held -> order-service acquisition timeouts -> gateway 502/504
  auth_failure     auth-service cannot load its signing key -> login failures -> gateway 502

The generator knows which fault it simulates (it has to produce it), but the backend never
receives that information: only plain telemetry goes over the wire.

Examples
  # stream live into the backend in real time
  python tools/simulate.py --live --scenario pool_exhaustion
  # write a replayable JSONL dataset
  python tools/simulate.py --scenario pool_exhaustion --out data/sample_pool_exhaustion.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

SERVICES = ["gateway", "auth-service", "user-service", "order-service", "postgresql-pool"]
ROUTES = [
    ("POST /auth/login", "auth-service", 0.3),
    ("GET /users/{id}", "user-service", 0.3),
    ("GET /orders", "order-service", 0.25),
    ("POST /orders", "order-service", 0.15),
]
POOL_MAX = 5


def iso(epoch: float) -> str:
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class Generator:
    def __init__(self, scenario: str, seed: int, rps: float) -> None:
        self.scenario = scenario
        self.rng = random.Random(seed)
        self.rps = rps
        self.window: List[Dict[str, Any]] = []  # per-interval request outcomes for metrics
        self.last_metric_ts: Optional[float] = None
        self.fault_elapsed = 0.0

    # --------------------------------------------------------------- helpers
    def uid(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def span_id(self) -> str:
        return "%016x" % self.rng.getrandbits(64)

    def log(self, ts, service, level, message, trace_id=None, **attrs) -> Dict[str, Any]:
        return {
            "id": self.uid(), "type": "log", "timestamp": iso(ts), "service": service,
            "trace_id": trace_id, "level": level, "message": message, "attributes": attrs,
        }

    def metric(self, ts, service, name, value, unit, **attrs) -> Dict[str, Any]:
        return {
            "id": self.uid(), "type": "metric", "timestamp": iso(ts), "service": service,
            "trace_id": None, "name": name, "value": round(value, 2), "unit": unit, "attributes": attrs,
        }

    def span(self, ts, service, trace_id, span_id, parent, operation, duration, status,
             target=None, **attrs) -> Dict[str, Any]:
        return {
            "id": self.uid(), "type": "trace", "timestamp": iso(ts), "service": service,
            "trace_id": trace_id, "span_id": span_id, "parent_span_id": parent,
            "operation": operation, "target_service": target, "duration_ms": round(duration, 1),
            "status": status, "attributes": attrs,
        }

    # --------------------------------------------------------------- pool model
    def pool_state(self, phase: str) -> Dict[str, float]:
        if self.scenario == "pool_exhaustion" and phase == "fault":
            # The fault controller grabs connections one by one over ~8 s, then holds all of them.
            held = min(POOL_MAX, 1 + int(self.fault_elapsed / 2))
            active = max(held, min(POOL_MAX, held + self.rng.randint(0, 1)))
            waiting = 0 if held < POOL_MAX else self.rng.randint(6, 14)
            return {"active": active, "held": held, "waiting": waiting, "exhausted": held >= POOL_MAX}
        active = self.rng.choice([0, 1, 1, 1, 2])
        return {"active": active, "held": 0, "waiting": 0, "exhausted": False}

    # --------------------------------------------------------------- one request
    def request(self, ts: float, phase: str, pool: Dict[str, float]) -> List[Dict[str, Any]]:
        r = self.rng.random()
        acc = 0.0
        route, target = ROUTES[-1][0], ROUTES[-1][1]
        for name, svc, weight in ROUTES:
            acc += weight
            if r <= acc:
                route, target = name, svc
                break
        trace_id = uuid.UUID(int=self.rng.getrandbits(128)).hex
        gw_span, gw_client, svc_span = self.span_id(), self.span_id(), self.span_id()
        out: List[Dict[str, Any]] = []
        child_spans: List[Dict[str, Any]] = []
        method, path = route.split(" ", 1)
        user_id = self.rng.randint(1000, 9999)
        path = path.replace("{id}", str(user_id))

        svc_status, svc_http, svc_ms = "OK", 200, self.rng.uniform(15, 60)
        failure_kind = None

        if target == "order-service":
            pool_wait = self.rng.uniform(0.5, 4) if pool["active"] < POOL_MAX else 0
            if pool["exhausted"] and self.rng.random() < 0.96:
                acquire_ms = 2000 + self.rng.uniform(0, 40)
                acq_span = self.span_id()
                child_spans.append(self.span(
                    ts + 0.003, "order-service", trace_id, acq_span, svc_span, "acquire_db_connection",
                    acquire_ms, "ERROR", target="postgresql-pool", error_type="PoolTimeout",
                    pool_active=POOL_MAX, pool_max=POOL_MAX, pool_waiting=int(pool["waiting"]),
                ))
                out.append(self.log(
                    ts + acquire_ms / 1000, "order-service", "ERROR",
                    f"Database connection acquisition timed out after 2000ms "
                    f"(pool active={POOL_MAX}/{POOL_MAX}, waiting={int(pool['waiting'])})",
                    trace_id, error_type="PoolTimeout", route=route,
                ))
                svc_status, svc_http, svc_ms = "ERROR", 503, acquire_ms + self.rng.uniform(5, 20)
                failure_kind = "order"
            else:
                acquire_ms = pool_wait if not pool["exhausted"] else self.rng.uniform(800, 1900)
                q_ms = self.rng.uniform(4, 25)
                acq_span, q_span = self.span_id(), self.span_id()
                child_spans.append(self.span(
                    ts + 0.003, "order-service", trace_id, acq_span, svc_span, "acquire_db_connection",
                    acquire_ms, "OK", target="postgresql-pool",
                    pool_active=int(pool["active"]), pool_max=POOL_MAX,
                ))
                child_spans.append(self.span(
                    ts + 0.004 + acquire_ms / 1000, "order-service", trace_id, q_span, svc_span,
                    "SELECT orders" if method == "GET" else "INSERT orders", q_ms, "OK",
                    target="postgresql-pool", db_system="postgresql",
                ))
                svc_ms = acquire_ms + q_ms + self.rng.uniform(5, 20)
        elif target == "auth-service":
            if self.scenario == "auth_failure" and phase == "fault" and self.rng.random() < 0.9:
                svc_status, svc_http, svc_ms = "ERROR", 500, self.rng.uniform(8, 25)
                failure_kind = "auth"
                out.append(self.log(
                    ts + svc_ms / 1000, "auth-service", "ERROR",
                    "Token signing failed: signing key 'jwt-signing-key-v2' could not be loaded from key store",
                    trace_id, error_type="KeyStoreUnavailable", route=route,
                ))
            else:
                svc_ms = self.rng.uniform(20, 70)
        else:  # user-service
            svc_ms = self.rng.uniform(12, 45)

        svc_attrs = {"http_status_code": svc_http, "http_route": route}
        if failure_kind == "order":
            svc_attrs["error_type"] = "PoolTimeout"
        if failure_kind == "auth":
            svc_attrs["error_type"] = "KeyStoreUnavailable"
        out.append(self.span(ts + 0.002, target, trace_id, svc_span, gw_client, f"{method} {route.split(' ',1)[1]}",
                             svc_ms, svc_status, **svc_attrs))
        out.extend(child_spans)

        gw_ms_client = svc_ms + self.rng.uniform(1, 4)
        if svc_status == "ERROR":
            gw_http = 504 if (failure_kind == "order" and self.rng.random() < 0.35) else 502
            gw_status = "ERROR"
        else:
            gw_http, gw_status = 200, "OK"
        out.append(self.span(ts + 0.001, "gateway", trace_id, gw_client, gw_span, f"proxy {target}",
                             gw_ms_client, gw_status, target=target, http_status_code=svc_http))
        gw_total = gw_ms_client + self.rng.uniform(1, 5)
        out.append(self.span(ts, "gateway", trace_id, gw_span, None, route, gw_total, gw_status,
                             http_status_code=gw_http, http_method=method, http_path=path))
        if gw_status == "ERROR":
            out.append(self.log(
                ts + gw_total / 1000, "gateway", "ERROR",
                f"{route} -> upstream {target} responded {svc_http}; returning {gw_http} to client",
                trace_id, upstream=target, http_status_code=gw_http,
            ))
        elif self.rng.random() < 0.05:
            out.append(self.log(ts + gw_total / 1000, "gateway", "INFO", f"{route} {gw_http} {gw_total:.0f}ms", trace_id))

        self.window.append({"ts": ts, "target": target, "svc_ms": svc_ms, "svc_err": svc_status == "ERROR",
                            "gw_ms": gw_total, "gw_err": gw_status == "ERROR"})
        return out

    # --------------------------------------------------------------- metrics
    def metrics(self, ts: float, pool: Dict[str, float], interval: float) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        win = [w for w in self.window if w["ts"] > ts - interval]
        self.window = win

        def emit(service: str, rows: List[Dict[str, Any]], ms_key: str, err_key: str) -> None:
            n = len(rows)
            if n == 0:
                return
            lat = sum(r[ms_key] for r in rows) / n
            err = 100.0 * sum(1 for r in rows if r[err_key]) / n
            out.append(self.metric(ts, service, "request_latency_ms", lat, "ms", window_seconds=interval))
            out.append(self.metric(ts, service, "http_error_rate", err, "percent", window_seconds=interval))
            out.append(self.metric(ts, service, "http_request_count", n, "requests", window_seconds=interval))

        emit("gateway", win, "gw_ms", "gw_err")
        for svc in ("auth-service", "user-service", "order-service"):
            emit(svc, [w for w in win if w["target"] == svc], "svc_ms", "svc_err")
        util = 100.0 * pool["active"] / POOL_MAX
        out.append(self.metric(ts, "postgresql-pool", "pool_utilization", util, "percent",
                               active_connections=int(pool["active"]), max_connections=POOL_MAX))
        out.append(self.metric(ts, "postgresql-pool", "pool_active_connections", pool["active"], "connections",
                               max_connections=POOL_MAX))
        out.append(self.metric(ts, "postgresql-pool", "pool_waiting_requests", pool["waiting"], "requests"))
        if pool["exhausted"]:
            out.append(self.log(ts, "order-service", "WARN",
                                f"Connection pool exhausted: {POOL_MAX}/{POOL_MAX} connections in use, "
                                f"{int(pool['waiting'])} requests waiting", None, pool="order-db"))
        return out

    # --------------------------------------------------------------- one second
    def tick(self, ts: float, phase: str, dt: float = 1.0) -> List[Dict[str, Any]]:
        if phase == "fault":
            self.fault_elapsed += dt
        pool = self.pool_state(phase)
        out: List[Dict[str, Any]] = []
        n = max(1, int(round(self.rps * dt + self.rng.uniform(-1, 1))))
        for _ in range(n):
            out.extend(self.request(ts + self.rng.uniform(0, dt), phase, pool))
        if self.last_metric_ts is None or ts - self.last_metric_ts >= 5:
            out.extend(self.metrics(ts, pool, 5.0))
            self.last_metric_ts = ts
        out.sort(key=lambda r: r["timestamp"])
        return out


def phases(args: argparse.Namespace) -> List[tuple]:
    return [("healthy", args.healthy), ("fault", args.fault), ("recovery", args.recovery)]


def post(url: str, records: List[Dict[str, Any]]) -> Optional[dict]:
    data = json.dumps(records).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "X-Sherlog-Source": "simulator"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:  # keep streaming even if the backend restarts
        print(f"  ! post failed: {e}", file=sys.stderr)
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", choices=["pool_exhaustion", "auth_failure", "healthy"], default="pool_exhaustion")
    ap.add_argument("--healthy", type=int, default=45, help="seconds of healthy traffic")
    ap.add_argument("--fault", type=int, default=75, help="seconds of faulty traffic")
    ap.add_argument("--recovery", type=int, default=50, help="seconds of recovered traffic")
    ap.add_argument("--rps", type=float, default=6.0, help="gateway requests per second")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--live", action="store_true", help="stream to the backend in real time")
    ap.add_argument("--url", default="http://localhost:8000/telemetry")
    ap.add_argument("--speed", type=float, default=1.0, help="live mode: time multiplier")
    ap.add_argument("--out", help="write JSONL to this file instead of streaming")
    ap.add_argument("--start", default="2026-12-08T14:00:00Z", help="dataset mode: first timestamp")
    args = ap.parse_args()

    scenario = args.scenario if args.scenario != "healthy" else "pool_exhaustion"
    gen = Generator(scenario, args.seed, args.rps)
    plan = phases(args) if args.scenario != "healthy" else [("healthy", args.healthy + args.fault + args.recovery)]

    if args.out:
        t0 = datetime.fromisoformat(args.start.replace("Z", "+00:00")).timestamp()
        count = 0
        with open(args.out, "w") as fh:
            t = t0
            for phase, secs in plan:
                for _ in range(secs):
                    for rec in gen.tick(t, phase):
                        fh.write(json.dumps(rec) + "\n")
                        count += 1
                    t += 1
        print(f"wrote {count} records to {args.out}")
        return

    if not args.live:
        ap.error("choose --live or --out")
    print(f"streaming '{args.scenario}' to {args.url} (speed x{args.speed})")
    for phase, secs in plan:
        print(f"-> phase: {phase} ({secs}s)")
        for _ in range(secs):
            started = time.time()
            batch = gen.tick(started, phase)
            res = post(args.url, batch)
            if res and res.get("rejected"):
                print(f"  ! {len(res['rejected'])} rejected: {res['rejected'][:1]}", file=sys.stderr)
            time.sleep(max(0.0, 1.0 / args.speed - (time.time() - started)))
    print("done")


if __name__ == "__main__":
    main()
