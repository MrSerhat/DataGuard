"""Deliver queued alerts to an explicitly configured local webhook receiver."""

import json
import re
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit


def parse_endpoint(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or not parsed.port
        or parsed.netloc != f"127.0.0.1:{parsed.port}"
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"/[A-Za-z0-9/_-]*", parsed.path)
        or url != f"http://127.0.0.1:{parsed.port}{parsed.path}"
    ):
        raise ValueError("Use a local webhook URL such as http://127.0.0.1:8765/alerts")
    return parsed.port, parsed.path


def queue_alerts(store, endpoint, limit):
    with store.connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (store.schema,))
        if db.execute(
            "SELECT 1 FROM webhook_deliveries WHERE endpoint <> %s AND delivered_at IS NULL LIMIT 1",
            (endpoint,),
        ).fetchone():
            raise ValueError("Pending alerts are bound to another local webhook URL")
        db.execute(
            """
            INSERT INTO webhook_deliveries(batch_id, endpoint)
            SELECT a.batch_id, %s FROM alerts a
            WHERE NOT EXISTS (SELECT 1 FROM webhook_deliveries w WHERE w.batch_id = a.batch_id)
            ORDER BY a.created_at, a.batch_id
            LIMIT %s
            ON CONFLICT (batch_id) DO NOTHING
            """,
            (endpoint, limit),
        )
        return [
            row[0]
            for row in db.execute(
                """
                SELECT w.batch_id FROM webhook_deliveries w JOIN alerts a USING (batch_id)
                WHERE w.endpoint = %s AND w.delivered_at IS NULL
                ORDER BY w.attempts, a.created_at, a.batch_id LIMIT %s
                """,
                (endpoint, limit),
            )
        ]


def post_alert(port, path, delivery_id, batch_id, count):
    body = json.dumps(
        {
            "type": "dataguard.quarantine.v1",
            "delivery_id": str(delivery_id),
            "batch_id": batch_id,
            "quarantined_count": count,
        },
        separators=(",", ":"),
    ).encode()
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(
            "POST",
            path,
            body,
            {"Content-Type": "application/json", "Idempotency-Key": str(delivery_id)},
        )
        return connection.getresponse().status
    except (OSError, HTTPException):
        return None
    finally:
        connection.close()


def deliver(store, batch_id, port, path):
    with store.connect() as db:
        record = db.execute(
            """
            SELECT w.delivery_id, a.quarantined_count
            FROM webhook_deliveries w JOIN alerts a USING (batch_id)
            WHERE w.batch_id = %s AND w.delivered_at IS NULL
            FOR UPDATE OF w SKIP LOCKED
            """,
            (batch_id,),
        ).fetchone()
        if record is None:
            return None
        delivery_id, count = record
        status = post_alert(port, path, delivery_id, batch_id, count)
        delivered = status is not None and 200 <= status < 300
        db.execute(
            """
            UPDATE webhook_deliveries SET attempts = attempts + 1, last_http_status = %s,
                delivered_at = CASE WHEN %s THEN now() ELSE NULL END
            WHERE batch_id = %s
            """,
            (status, delivered, batch_id),
        )
        return delivered


def flush_alerts(store, endpoint, limit=20):
    port, path = parse_endpoint(endpoint)
    if not 1 <= limit <= 50:
        raise ValueError("The webhook batch limit must be between 1 and 50")
    attempted = delivered = 0
    for batch_id in queue_alerts(store, endpoint, limit):
        outcome = deliver(store, batch_id, port, path)
        if outcome is not None:
            attempted += 1
            delivered += int(outcome)
    with store.connect() as db:
        pending = db.execute("""
            SELECT count(*) FROM alerts a LEFT JOIN webhook_deliveries w USING (batch_id)
            WHERE w.delivered_at IS NULL
            """).fetchone()[0]
    return {
        "attempted": attempted,
        "delivered": delivered,
        "failed": attempted - delivered,
        "pending": pending,
    }
