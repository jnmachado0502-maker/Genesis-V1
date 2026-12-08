"""HTTP layer. Skipped automatically where FastAPI / httpx are not installed (they are in CI)."""
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

from adaptive_lab.api import create_app  # noqa: E402
from adaptive_lab.ledger import Ledger  # noqa: E402
from adaptive_lab.walkforward import Config, run_experiment  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory, bars):
    from conftest import FAST
    d = tmp_path_factory.mktemp("api")
    run_experiment(bars, Config.from_dict(dict(FAST, since=str(bars.index[0]))), Ledger(d / "l.sqlite"), d / "runs", run_id="a", log=lambda *a: None)
    fe = d / "fe"; fe.mkdir(); (fe / "index.html").write_text("<html>dash</html>")
    return TestClient(create_app(db=d / "l.sqlite", runs=d / "runs", frontend=fe))


def test_endpoints(client):
    assert client.get("/api/health").json()["simulation_only"] is True
    assert client.get("/api/runs").json()[0]["run_id"] == "a"
    assert client.get("/api/runs/a").json()["status"] == "done"
    assert client.get("/api/runs/a/metrics", params={"phase": "holdout"}).status_code == 200
    assert client.get("/api/runs/a/calibration").json()["n"] > 0
    assert client.get("/api/runs/a/equity", params={"threshold": 0.02}).status_code == 200
    assert client.get("/api/runs/a/rolling", params={"window": 50}).status_code == 200
    assert client.get("/api/runs/a/regimes").status_code == 200
    assert client.get("/api/runs/a/drift").status_code == 200
    p = client.get("/api/runs/a/predictions", params={"correct": "false", "model": "ensemble", "limit": 5}).json()
    assert p and all(r["correct"] == 0 for r in p)
    assert client.get("/api/live/status").status_code == 200
    assert "dash" in client.get("/").text


def test_errors(client):
    assert client.get("/api/runs/nope").status_code == 404
    assert "error" in client.get("/api/runs/nope").json()
    assert client.get("/api/runs/a/calibration", params={"model": "zzz"}).status_code == 404
    assert client.get("/api/runs/a/predictions", params={"limit": 0}).status_code == 422
    assert client.get("/api/runs/a/equity", params={"threshold": 0.9}).status_code == 400
