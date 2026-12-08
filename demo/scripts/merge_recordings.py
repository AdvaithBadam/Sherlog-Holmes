import argparse
from datetime import datetime
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


SERVICES = ("gateway", "auth-service", "order-service", "user-service", "postgresql-pool")


def offsets(directory: Path) -> dict:
    result = {}
    for service in SERVICES:
        path = directory / f"{service}.jsonl"
        result[service] = path.stat().st_size if path.exists() else 0
    return result


def read_records(directory: Path, starts: dict | None = None) -> list[dict]:
    records = []
    for service in SERVICES:
        path = directory / f"{service}.jsonl"
        if not path.exists():
            continue
        with path.open("rb") as source:
            offset = (starts or {}).get(service, 0)
            if offset:
                source.seek(offset - 1)
                if source.read(1) != b"\n":
                    source.readline()  # The initial checkpoint fell inside an older record.
            for line in source:
                if not line.endswith(b"\n"):
                    break  # The writer is still appending this record.
                records.append(json.loads(line))
    return sorted(records, key=lambda r: (datetime.fromisoformat(r["timestamp"]), r["id"]))


def write_records(path: Path, records: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        for row in records:
            output.write(json.dumps(row, separators=(",", ":")) + "\n")
    Path(output.name).replace(path)
    print(f"{path} ({len(records)} records)")


def main():
    parser = argparse.ArgumentParser(description="Sort and merge the five service JSONL streams.")
    parser.add_argument("--directory", type=Path, default=Path("recordings"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    path = args.output or args.directory / "merged.jsonl"
    if path.resolve() in {(args.directory / f"{s}.jsonl").resolve() for s in SERVICES}:
        parser.error("output must be separate from the source files")
    records = read_records(args.directory)
    if not records:
        parser.exit(1, "No complete telemetry records found. Check --directory.\n")
    write_records(path, records)


if __name__ == "__main__":
    main()
