import asyncio
from fastapi.testclient import TestClient
import app.main as main_mod
from app.main import app
from app.services.usage_tracker import FreeTierUsageTracker, OCI_FREE_EGRESS_BYTES


def test_usage_tracker_records_requests_and_alerts_once(tmp_path):
    state_file = tmp_path / "usage_state.json"
    tracker = FreeTierUsageTracker(state_file=state_file)
    tracker.record_request("/api/v1/remove-bg", 1024 * 1024, 42.5)
    assert tracker.requests_total == 1
    assert tracker.heavy_ml_today == 1

    # Simulate 80% of 10 TB egress to verify 75% alert fires once and persists
    tracker.egress_bytes_month = int(OCI_FREE_EGRESS_BYTES * 0.80)
    tracker.record_request("/api/v1/health", 100, 5.0)
    tracker.save_state()

    reloaded = FreeTierUsageTracker(state_file=state_file)
    assert reloaded.egress_bytes_month == tracker.egress_bytes_month
    assert reloaded.requests_today == 2

    snap = tracker.get_snapshot()
    assert snap["oci_free_tier_egress"]["used_pct"] >= 80.0
    assert any("75" in a or "OCI Egress" in a for a in snap["alerts"])
    assert snap["status"] == "warning"


def test_ml_concurrency_backpressure_returns_503(monkeypatch):
    busy_sem = asyncio.Semaphore(0)
    monkeypatch.setattr(main_mod, "_ML_SEMAPHORE", busy_sem)
    monkeypatch.setattr(main_mod, "_ML_WAIT_TIMEOUT_S", 0.01)

    client = TestClient(app)
    resp = client.post("/api/v1/remove-bg", json={"image_url": "https://example.com/a.png"})
    assert resp.status_code == 503
    assert resp.headers.get("Retry-After") == "5"
    assert resp.json()["error"] == "ServiceBusy"


def test_free_tier_usage_endpoint_and_headers():
    client = TestClient(app)
    resp = client.get("/api/v1/usage/free-tier")
    assert resp.status_code == 200
    assert "X-Request-Latency-Ms" in resp.headers
    assert "X-Response-Bytes" in resp.headers
    assert "X-FreeTier-Egress-Pct" in resp.headers
    body = resp.json()
    assert "oci_free_tier_egress" in body
    assert body["oci_free_tier_egress"]["limit_tb"] == 10.0
    assert "system" in body

