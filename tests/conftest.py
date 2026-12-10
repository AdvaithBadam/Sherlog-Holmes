import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "tools"))

os.environ["DETECTOR_ENABLED"] = "0"  # tests drive detection explicitly
os.environ.setdefault("INVESTIGATION_MODE", "mock")
# A developer's .env may point at real systems (the demo's fault controller, an engine
# service, the Gemini API). Tests must never reach them, so blank these before config
# loads .env (python-dotenv does not override variables that are already set).
for _var in ("DEMO_CONTROL_URL", "INVESTIGATOR_URL", "GEMINI_API_KEY"):
    os.environ[_var] = ""

import storage  # noqa: E402
import graph as graph_mod  # noqa: E402
from timeutil import to_epoch  # noqa: E402

DATA = ROOT / "data"


@pytest.fixture(autouse=True)
def fresh_storage():
    storage.set_storage(storage.Storage(":memory:"))
    graph_mod.invalidate()
    yield
    graph_mod.invalidate()


def load_dataset(name):
    with open(DATA / name) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def run_dataset(records, step=2.0, tail=40.0):
    """Feed records in time order and run the detector every `step` seconds of dataset time."""
    import collector
    import detector

    records = sorted(records, key=lambda r: to_epoch(r["timestamp"]))
    t0 = to_epoch(records[0]["timestamp"])
    t_end = to_epoch(records[-1]["timestamp"]) + tail
    i, t, events = 0, t0, []
    while t <= t_end:
        batch = []
        while i < len(records) and to_epoch(records[i]["timestamp"]) <= t:
            batch.append(records[i])
            i += 1
        if batch:
            collector.ingest(batch)
        res = detector.evaluate(now=t)
        for kind in ("created", "resolved"):
            if res[kind]:
                events.append((t - t0, kind, res[kind]))
        t += step
    return events


@pytest.fixture
def pool_dataset():
    return load_dataset("sample_pool_exhaustion.jsonl")


@pytest.fixture
def auth_dataset():
    return load_dataset("sample_auth_failure.jsonl")
