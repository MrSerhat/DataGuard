"""Exercise recovery and measure bounded synthetic batches in scratch schemas."""

import json
import platform
import statistics
import time

from dataguard.store import scratch_store


def order(event_id, amount):
    return {"event_id": event_id, "amount_minor": amount, "currency": "USD"}


def jsonl(records):
    return "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records).encode()


def demo(dsn):
    initial = jsonl([order("order-101", 500), order("order-102", -12)]) + b"{malformed\n"
    correction = jsonl([order("order-102", 350), order("order-101", 500)])
    with scratch_store(dsn) as store:
        first = store.ingest("initial", initial)
        before = store.status()
        if before != {"batches": 1, "orders": 1, "deliveries": 3, "alerts": 1, "recovered": 0}:
            raise RuntimeError("Unexpected state after initial quarantine")

        try:
            store.ingest("correction", correction, fail_before_commit=True)
        except RuntimeError as error:
            if str(error) != "Injected failure before commit":
                raise
        else:
            raise RuntimeError("Injected failure did not fire")
        if store.status() != before:
            raise RuntimeError("Failed repair changed committed state")

        repaired = store.ingest("correction", correction)
        replay = store.ingest("correction", correction)
        after = store.status()
        if (
            not replay["replayed"]
            or {**replay, "replayed": False} != repaired
            or after != {"batches": 2, "orders": 2, "deliveries": 5, "alerts": 1, "recovered": 1}
        ):
            raise RuntimeError("Unexpected state after recovery and replay")
        with store.connect() as db:
            alerts = db.execute("SELECT batch_id, quarantined_count FROM alerts").fetchall()
            lineage = db.execute(
                "SELECT batch_id, line_no, event_id, recovered_by FROM deliveries "
                "WHERE recovered_by IS NOT NULL"
            ).fetchall()
            amounts = db.execute("SELECT sum(amount_minor) FROM orders").fetchone()[0]
            server = db.execute("SHOW server_version").fetchone()[0]
        if (
            alerts != [("initial", 2)]
            or lineage != [("initial", 2, "order-102", "correction")]
            or amounts != 850
        ):
            raise RuntimeError("Order total, alert or recovery lineage did not verify")
        return {
            "scope": "synthetic local orders in an isolated PostgreSQL schema",
            "postgresql": server,
            "fixture": "order-contract-demo-v1",
            "initial": first,
            "correction": repaired,
            "counts": after,
            "accepted_amount_minor": int(amounts),
            "alert": {"batch_id": "initial", "quarantined_count": 2},
            "recovery": {
                "batch_id": "initial",
                "line": 2,
                "event_id": "order-102",
                "by": "correction",
            },
            "rollback_verified": True,
            "replay_verified": True,
        }


def benchmark(dsn, rows, repeats):
    source = jsonl(
        order(f"order-{number}", -1 if number % 10 == 0 else 100) for number in range(1, rows + 1)
    )
    runs = []
    for _ in range(repeats):
        with scratch_store(dsn) as store:
            start = time.perf_counter()
            report = store.ingest("benchmark", source)
            elapsed = round(time.perf_counter() - start, 6)
            if report["quarantined"] != rows // 10 or report["accepted"] != rows - rows // 10:
                raise RuntimeError("Benchmark totals did not reconcile")
            with store.connect() as db:
                server = db.execute("SHOW server_version").fetchone()[0]
            runs.append(elapsed)
    return {
        "scope": "local single-client transaction including validation, writes and commit",
        "host": platform.platform(),
        "python": platform.python_version(),
        "postgresql": server,
        "rows": rows,
        "accepted": report["accepted"],
        "quarantined": report["quarantined"],
        "sha256": report["sha256"],
        "samples_seconds": runs,
        "median_seconds": statistics.median(runs),
    }
