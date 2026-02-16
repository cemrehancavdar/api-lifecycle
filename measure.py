"""Client-side lifecycle measurement script.

Sends requests to the deployed API, reads timing headers, and computes
the full lifecycle breakdown including network latency.

Usage:
    uv run measure.py --base-url https://api-lifecycle-bench.fly.dev
    uv run measure.py --base-url http://localhost:8080
"""

import argparse
import json
import statistics
import time
from dataclasses import dataclass, field

import httpx

WARMUP_REQUESTS = 30
MEASURE_REQUESTS = 200


@dataclass
class Measurement:
    client_total_ms: float = 0.0
    network_ms: float = 0.0
    total_server_ms: float = 0.0
    framework_ms: float = 0.0
    db_total_ms: float = 0.0
    db_driver_ms: float = 0.0
    db_orm_overhead_ms: float = 0.0
    serialize_ms: float = 0.0
    encode_ms: float = 0.0
    query_count: int = 0
    response_size_bytes: int = 0


@dataclass
class ScenarioResult:
    name: str
    measurements: list[Measurement] = field(default_factory=list)

    def _values(self, attr: str) -> list[float]:
        return [getattr(m, attr) for m in self.measurements]

    def summary(self) -> dict:
        attrs = [
            "client_total_ms",
            "network_ms",
            "total_server_ms",
            "framework_ms",
            "db_total_ms",
            "db_driver_ms",
            "db_orm_overhead_ms",
            "serialize_ms",
            "encode_ms",
        ]
        medians = {}
        for attr in attrs:
            vals = self._values(attr)
            medians[attr] = statistics.median(vals) if vals else 0.0

        total = medians["client_total_ms"]
        pcts = {}
        if total > 0:
            for attr in attrs:
                if attr != "client_total_ms":
                    pcts[attr + "_pct"] = (medians[attr] / total) * 100.0

        size_values = [m.response_size_bytes for m in self.measurements]
        median_size = int(statistics.median(size_values)) if size_values else 0

        return {
            "scenario": self.name,
            "sample_count": len(self.measurements),
            "median_ms": {k: round(v, 3) for k, v in medians.items()},
            "percentage_of_total": {k: round(v, 1) for k, v in pcts.items()},
            "median_query_count": statistics.median([m.query_count for m in self.measurements]),
            "response_size_bytes": median_size,
        }


def measure_request(client: httpx.Client, url: str) -> Measurement:
    t_start = time.perf_counter()
    resp = client.get(url)
    client_total_ms = (time.perf_counter() - t_start) * 1000.0

    total_server = float(resp.headers.get("x-total-server", "0"))
    framework = float(resp.headers.get("x-framework", "0"))
    db_total = float(resp.headers.get("x-db-total", "0"))
    db_driver = float(resp.headers.get("x-db-driver", "0"))
    db_orm = float(resp.headers.get("x-db-orm-overhead", "0"))
    serialize = float(resp.headers.get("x-serialize", "0"))
    encode = float(resp.headers.get("x-encode", "0"))
    query_count = int(resp.headers.get("x-db-query-count", "0"))
    response_size = int(resp.headers.get("x-response-size", "0"))
    network_ms = max(0.0, client_total_ms - total_server)

    return Measurement(
        client_total_ms=client_total_ms,
        network_ms=network_ms,
        total_server_ms=total_server,
        framework_ms=framework,
        db_total_ms=db_total,
        db_driver_ms=db_driver,
        db_orm_overhead_ms=db_orm,
        serialize_ms=serialize,
        encode_ms=encode,
        query_count=query_count,
        response_size_bytes=response_size,
    )


def _format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def run_scenario(
    client: httpx.Client, name: str, url: str, warmup: int, count: int
) -> ScenarioResult:
    print(f"\n  {name}: warming up ({warmup})...", end="", flush=True)
    for _ in range(warmup):
        measure_request(client, url)

    print(f" measuring ({count})...", end="", flush=True)
    result = ScenarioResult(name=name)
    for _ in range(count):
        m = measure_request(client, url)
        result.measurements.append(m)

    s = result.summary()
    total = s["median_ms"]["client_total_ms"]
    server = s["median_ms"]["total_server_ms"]
    net_pct = s["percentage_of_total"].get("network_ms_pct", 0)
    size = _format_bytes(s["response_size_bytes"])
    print(f" done. {total:.1f}ms total, {server:.1f}ms server, {net_pct:.0f}% network, {size}")
    return result


def print_results(results: list[ScenarioResult]) -> None:
    print("\n" + "=" * 90)
    print("API REQUEST LIFECYCLE BREAKDOWN")
    print("=" * 90)

    for r in results:
        s = r.summary()
        med = s["median_ms"]
        pct = s["percentage_of_total"]
        total = med["client_total_ms"]
        size = _format_bytes(s["response_size_bytes"])

        print(f"\n--- {s['scenario']} (median of {s['sample_count']} requests) ---")
        print(f"  Total client time:  {total:.2f} ms")
        print(f"  Queries executed:   {int(s['median_query_count'])}")
        print(f"  Response size:      {size}")
        print()

        phases = [
            ("Network (round-trip)", "network_ms", "network_ms_pct"),
            ("Framework (routing/DI)", "framework_ms", "framework_ms_pct"),
            ("DB: ORM overhead", "db_orm_overhead_ms", "db_orm_overhead_ms_pct"),
            ("DB: Driver+Postgres", "db_driver_ms", "db_driver_ms_pct"),
            ("Serialize (Pydantic)", "serialize_ms", "serialize_ms_pct"),
            ("Encode (json)", "encode_ms", "encode_ms_pct"),
        ]

        bar_width = 50
        for label, ms_key, pct_key in phases:
            ms_val = med.get(ms_key, 0.0)
            pct_val = pct.get(pct_key, 0.0)
            bar_len = max(0, int(pct_val / 100.0 * bar_width))
            bar = "#" * bar_len
            print(f"  {label:<25s} {ms_val:>7.2f} ms  {pct_val:>5.1f}%  |{bar}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure API request lifecycle")
    parser.add_argument(
        "--base-url",
        default="http://localhost:8080",
        help="Base URL of the API (default: http://localhost:8080)",
    )
    parser.add_argument("--count", type=int, default=MEASURE_REQUESTS)
    parser.add_argument("--warmup", type=int, default=WARMUP_REQUESTS)
    parser.add_argument("--output", type=str, default=None, help="Save JSON results to file")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    print(f"Measuring lifecycle at: {base}")
    print(f"Warmup: {args.warmup}, Measurements: {args.count}")

    client = httpx.Client(timeout=30.0)

    try:
        resp = client.get(f"{base}/api/health")
        resp.raise_for_status()
        print(f"Health: {resp.json()}")
    except Exception as e:
        print(f"Health check failed: {e}")
        return

    scenarios = [
        ("Health check", f"{base}/api/health"),
        ("Single book + author", f"{base}/api/books/1"),
        ("100 books, full details", f"{base}/api/books?page=1&per_page=100"),
        ("100 books, N+1 queries", f"{base}/api/books/n-plus-one?page=1&per_page=100"),
    ]

    results = []
    for name, url in scenarios:
        r = run_scenario(client, name, url, warmup=args.warmup, count=args.count)
        results.append(r)

    print_results(results)

    if args.output:
        data = [r.summary() for r in results]
        with open(args.output, "w") as f:
            json.dump(data, f, indent=2)
        print(f"\nResults saved to {args.output}")

    client.close()


if __name__ == "__main__":
    main()
