"""Persist batch decisions, accepted orders, local alerts and correction lineage."""

import hashlib
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from dataguard.contract import VERSION, batch_lines, validate_line

DDL = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
BATCH_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Store:
    def __init__(self, dsn, schema="dataguard"):
        self.dsn = dsn
        self.schema = schema

    @contextmanager
    def connect(self):
        with psycopg.connect(self.dsn, connect_timeout=10) as db:
            db.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(self.schema)))
            yield db

    def initialize(self, *, temporary=False):
        command = "CREATE SCHEMA {}" if temporary else "CREATE SCHEMA IF NOT EXISTS {}"
        with self.connect() as db:
            db.execute(sql.SQL(command).format(sql.Identifier(self.schema)))
            db.execute(DDL)

    def ingest(self, batch_id, source, *, fail_before_commit=False):
        if not BATCH_ID.fullmatch(batch_id):
            raise ValueError("Batch ID must use 1–64 letters, digits, underscores or hyphens")
        lines = batch_lines(source)
        digest = hashlib.sha256(source).hexdigest()
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self.schema,))
            stored = db.execute(
                "SELECT source_sha256, contract_version, report FROM batches WHERE batch_id = %s",
                (batch_id,),
            ).fetchone()
            if stored:
                if stored[:2] != (digest, VERSION):
                    raise ValueError("Batch ID already belongs to a different input or contract")
                return {**stored[2], "replayed": True}

            db.execute(
                "INSERT INTO batches(batch_id, source_sha256, contract_version) VALUES (%s,%s,%s)",
                (batch_id, digest, VERSION),
            )
            counts = {"accepted": 0, "duplicate": 0, "quarantined": 0, "recovered": 0}
            for line_no, line in enumerate(lines, start=1):
                record, event_id, reasons = validate_line(line)
                outcome = "quarantined"
                if not reasons:
                    outcome, reasons, recovered = self.classify(db, batch_id, line_no, record)
                    counts["recovered"] += recovered
                db.execute(
                    "INSERT INTO deliveries(batch_id,line_no,event_id,outcome,reasons) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (batch_id, line_no, event_id, outcome, reasons),
                )
                counts[outcome] += 1
            if counts["quarantined"]:
                db.execute(
                    "INSERT INTO alerts(batch_id,quarantined_count) VALUES (%s,%s)",
                    (batch_id, counts["quarantined"]),
                )
            report = {"batch_id": batch_id, "contract_version": VERSION, "sha256": digest, **counts}
            db.execute(
                "UPDATE batches SET report = %s WHERE batch_id = %s", (Jsonb(report), batch_id)
            )
            db.execute(
                "INSERT INTO lineage_runs(batch_id,finished_at) VALUES "
                "(%s,GREATEST(transaction_timestamp(),clock_timestamp()))",
                (batch_id,),
            )
            if fail_before_commit:
                raise RuntimeError("Injected failure before commit")
            return {**report, "replayed": False}

    @staticmethod
    def classify(db, batch_id, line_no, record):
        event_id = record["event_id"]
        value = (record["amount_minor"], record["currency"])
        inserted = db.execute(
            "INSERT INTO orders(event_id,amount_minor,currency,batch_id,line_no) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
            (event_id, *value, batch_id, line_no),
        ).fetchone()
        if not inserted:
            stored = db.execute(
                "SELECT amount_minor,currency FROM orders WHERE event_id = %s", (event_id,)
            ).fetchone()
            return (
                ("duplicate", [], 0) if stored == value else ("quarantined", ["event_conflict"], 0)
            )

        recovered = db.execute(
            "UPDATE deliveries SET recovered_by = %s WHERE event_id = %s "
            "AND outcome = 'quarantined' AND recovered_by IS NULL "
            "AND NOT ('event_conflict' = ANY(reasons))",
            (batch_id, event_id),
        ).rowcount
        return "accepted", [], recovered

    def status(self):
        with self.connect() as db:
            counts = db.execute("""
                SELECT
                    (SELECT count(*) FROM batches),
                    (SELECT count(*) FROM orders),
                    (SELECT count(*) FROM deliveries),
                    (SELECT count(*) FROM alerts),
                    (SELECT count(*) FROM deliveries WHERE recovered_by IS NOT NULL)
                """).fetchone()
            return dict(
                zip(("batches", "orders", "deliveries", "alerts", "recovered"), counts, strict=True)
            )


@contextmanager
def scratch_store(dsn):
    store = Store(dsn, f"dataguard_run_{uuid4().hex}")
    store.initialize(temporary=True)
    try:
        yield store
    finally:
        with store.connect() as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(store.schema)))
