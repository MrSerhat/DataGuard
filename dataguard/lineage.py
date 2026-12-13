"""Export committed batch observations as a pair of OpenLineage RunEvents."""

from datetime import UTC
from uuid import uuid5

from dataguard.store import BATCH_ID

PRODUCER = "https://github.com/MrSerhat/DataGuard"
RUN_SCHEMA = "https://openlineage.io/spec/1-0-5/OpenLineage.json#/$defs/RunEvent"
STATS_SCHEMA = "https://openlineage.io/spec/facets/1-0-2/OutputStatisticsOutputDatasetFacet.json"


def dataset(namespace, name, count=None):
    item = {"namespace": namespace, "name": name}
    if count is not None:
        item["outputFacets"] = {
            "outputStatistics": {
                "_producer": PRODUCER,
                "_schemaURL": STATS_SCHEMA,
                "rowCount": count,
            }
        }
    return item


def export_lineage(store, batch_id, namespace):
    if not BATCH_ID.fullmatch(namespace) or not BATCH_ID.fullmatch(batch_id):
        raise ValueError(
            "Lineage batch ID and namespace each require 1–64 ASCII identifier characters"
        )
    with store.connect() as db:
        # For batches from earlier releases, record the observation time of the export itself.
        db.execute(
            "INSERT INTO lineage_runs(batch_id,historical) "
            "SELECT batch_id,true FROM batches WHERE batch_id = %s ON CONFLICT DO NOTHING",
            (batch_id,),
        )
        record = db.execute(
            "SELECT b.report,r.run_id,r.started_at,r.finished_at,r.historical "
            "FROM batches b JOIN lineage_runs r USING (batch_id) WHERE b.batch_id = %s",
            (batch_id,),
        ).fetchone()
        if record is None:
            raise ValueError(f"Unknown committed batch {batch_id}")
        origins = db.execute(
            "SELECT DISTINCT batch_id FROM deliveries WHERE recovered_by = %s "
            "AND batch_id <> %s ORDER BY batch_id",
            (batch_id, batch_id),
        ).fetchall()

    report, run_seed, started, finished, historical = record
    pg = f"{namespace}.postgresql"
    inputs = [dataset(f"{namespace}.jsonl", f"orders/{batch_id}/{report['sha256']}")]
    inputs.extend(dataset(pg, f"dataguard.deliveries/{origin}") for (origin,) in origins)
    outputs = [
        dataset(
            pg,
            f"dataguard.deliveries/{batch_id}",
            report["accepted"] + report["duplicate"] + report["quarantined"],
        )
    ]
    for field, name, rows in (
        ("accepted", "orders", report["accepted"]),
        ("quarantined", "alerts", 1),
        ("recovered", "recovery_links", report["recovered"]),
    ):
        if report[field]:
            outputs.append(dataset(pg, f"dataguard.{name}/{batch_id}", rows))
    base = {
        "schemaURL": RUN_SCHEMA,
        "producer": PRODUCER,
        "run": {"runId": str(uuid5(run_seed, namespace))},
        "job": {
            "namespace": namespace,
            "name": "dataguard.observe_order_batch"
            if historical
            else "dataguard.ingest_order_batch",
        },
        "inputs": inputs,
    }
    return [
        {**base, "eventType": "START", "eventTime": started.astimezone(UTC).isoformat()},
        {
            **base,
            "eventType": "COMPLETE",
            "eventTime": finished.astimezone(UTC).isoformat(),
            "outputs": outputs,
        },
    ]
