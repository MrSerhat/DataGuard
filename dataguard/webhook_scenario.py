"""Verify alert replay against an isolated HTTP receiver that deduplicates by key."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from dataguard.scenarios import jsonl, order
from dataguard.store import Store, scratch_store
from dataguard.webhook import flush_alerts


@contextmanager
def flaky_receiver():
    requests = []
    applied = {}

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            key = self.headers["Idempotency-Key"]
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((key, payload))
            applied.setdefault(key, payload)
            # The first response fails after the receiver has applied the notification.
            self.send_response(503 if len(requests) == 1 else 204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/alerts", requests, applied
        finally:
            server.shutdown()
            worker.join()


def verify_webhook(dsn):
    with scratch_store(dsn) as store, flaky_receiver() as (endpoint, requests, applied):
        store.ingest("initial", jsonl([order("order-101", -1)]))
        first = flush_alerts(store, endpoint)
        with store.connect() as db:
            before = db.execute(
                "SELECT delivery_id, attempts, last_http_status, delivered_at FROM webhook_deliveries"
            ).fetchone()
        resumed = Store(dsn, store.schema)
        retry = flush_alerts(resumed, endpoint)
        after = flush_alerts(resumed, endpoint)
        with store.connect() as db:
            final = db.execute(
                "SELECT delivery_id, attempts, last_http_status, delivered_at FROM webhook_deliveries"
            ).fetchone()
            postgres = db.execute("SHOW server_version").fetchone()[0]
        if (
            first != {"attempted": 1, "delivered": 0, "failed": 1, "pending": 1}
            or before[1:] != (1, 503, None)
            or retry != {"attempted": 1, "delivered": 1, "failed": 0, "pending": 0}
            or after != {"attempted": 0, "delivered": 0, "failed": 0, "pending": 0}
            or final[:3] != (before[0], 2, 204)
            or final[3] is None
            or len(requests) != 2
            or requests[0] != requests[1]
            or len(applied) != 1
        ):
            raise RuntimeError("Webhook retry, durable delivery or receiver deduplication failed")
        key, payload = requests[0]
        if (
            key != str(final[0])
            or payload["delivery_id"] != key
            or payload["batch_id"] != "initial"
            or payload["quarantined_count"] != 1
        ):
            raise RuntimeError("Unexpected alert metadata delivered to the receiver")
        return {
            "scope": "synthetic PostgreSQL alert and loopback HTTP receiver",
            "postgresql": postgres,
            "first_response": 503,
            "retry_response": 204,
            "first_flush": first,
            "retry_flush": retry,
            "after_delivery_flush": after,
            "requests_observed": len(requests),
            "effects_applied": len(applied),
            "same_idempotency_key": True,
            "same_payload": True,
            "durable_attempt_count": final[1],
        }
