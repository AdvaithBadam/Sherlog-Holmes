import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass, field
import math
import os
import random
from time import perf_counter

import httpx


ROUTES = (("GET", "/orders"), ("GET", "/users"), ("POST", "/auth"))


def positive(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return number


@dataclass
class Summary:
    counts: Counter = field(default_factory=Counter)
    total_ms: float = 0
    skipped: int = 0

    def __str__(self):
        total = self.counts.total()
        ok = sum(n for (_, status), n in self.counts.items() if 200 <= status < 300)
        routes = ", ".join(f"{path} {status or 'transport-error'} x{n}"
                           for (path, status), n in sorted(self.counts.items()))
        mean = self.total_ms / total if total else 0
        return f"{ok} succeeded, {total-ok} failed, {self.skipped} skipped, mean {mean:.1f} ms | {routes}"


async def generate(client: httpx.AsyncClient, gateway: str, rate: float, duration: float | None,
                   seed: int, concurrency: int = 16, weights=(60, 20, 20)) -> Summary:
    randomizer = random.Random(seed)
    summary = Summary()
    pending = set()

    async def send(method: str, path: str):
        start = perf_counter()
        try:
            response = await client.request(method, gateway.rstrip("/") + path)
            status = response.status_code
        except httpx.RequestError:
            status = 0
        summary.counts[path, status] += 1
        summary.total_ms += (perf_counter() - start) * 1000

    deadline = perf_counter() + duration if duration is not None else math.inf
    try:
        while perf_counter() < deadline:
            if len(pending) < concurrency:
                route = randomizer.choices(ROUTES, weights=weights)[0]
                task = asyncio.create_task(send(*route))
                pending.add(task)
                task.add_done_callback(pending.discard)
            else:
                summary.skipped += 1
            await asyncio.sleep(max(0, min(1 / rate, deadline - perf_counter())))
    finally:
        await asyncio.gather(*pending)
        print(summary, flush=True)
    return summary


async def main():
    parser = argparse.ArgumentParser(description="Send bounded concurrent demo traffic.")
    parser.add_argument("--gateway-url", default=os.getenv("GATEWAY_URL", "http://127.0.0.1:8001"))
    parser.add_argument("--rate", type=positive, default=3)
    parser.add_argument("--duration", type=positive)
    parser.add_argument("--seed", type=int, default=26)
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--weights", type=int, nargs=3, default=(60, 20, 20),
                        metavar=("ORDERS", "USERS", "AUTH"))
    args = parser.parse_args()
    if not 1 <= args.concurrency <= 256 or min(args.weights) < 0 or not sum(args.weights):
        parser.error("use concurrency 1..256 and nonnegative weights with a positive sum")
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await generate(client, args.gateway_url, args.rate, args.duration, args.seed,
                       args.concurrency, args.weights)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
