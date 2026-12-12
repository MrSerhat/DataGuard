import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from dataguard.scenarios import demo, jsonl, order
from dataguard.store import scratch_store


@pytest.fixture
def dsn():
    value = os.environ.get("DATAGUARD_TEST_DSN")
    if not value:
        pytest.skip("Set DATAGUARD_TEST_DSN for DataGuard PostgreSQL checks")
    return value


def test_quarantine_alert_rollback_and_recovery(dsn):
    result = demo(dsn)
    assert result["rollback_verified"] and result["replay_verified"]
    assert result["counts"]["recovered"] == 1


def test_conflict_keeps_original_order_and_alert(dsn):
    with scratch_store(dsn) as store:
        store.ingest("first", jsonl([order("a", 100)]))
        report = store.ingest("conflict", jsonl([order("a", 101)]))
        assert report["quarantined"] == 1
        with store.connect() as db:
            assert db.execute("SELECT amount_minor FROM orders").fetchone() == (100,)
            assert db.execute(
                "SELECT reasons FROM deliveries WHERE batch_id='conflict'"
            ).fetchone() == (["event_conflict"],)
        with pytest.raises(ValueError, match="different input"):
            store.ingest("first", jsonl([order("a", 101)]))
        assert store.status()["alerts"] == 1


def test_parallel_batch_replay_creates_one_alert_and_one_order(dsn):
    data = jsonl([order("a", 100), order("b", -1)])
    with scratch_store(dsn) as store, ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(store.ingest, "one", data) for _ in range(2)]
        assert sorted(result.result()["replayed"] for result in futures) == [False, True]
        assert store.status() == {
            "batches": 1,
            "orders": 1,
            "deliveries": 2,
            "alerts": 1,
            "recovered": 0,
        }
