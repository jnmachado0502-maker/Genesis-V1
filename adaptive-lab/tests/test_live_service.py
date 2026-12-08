import pandas as pd
import pytest

from adaptive_lab import data
from adaptive_lab.ledger import Ledger
from adaptive_lab.live import PaperLoop
from adaptive_lab.service import BadRequest, NotFound, Service
from adaptive_lab.walkforward import Config, run_experiment


@pytest.fixture(scope="module")
def bars():
    return data.synthetic(n_minutes=60 * 24 * 20, seed=2)


@pytest.fixture(scope="module")
def trained(tmp_path_factory, bars):
    from conftest import FAST
    d = tmp_path_factory.mktemp("live")
    cut = bars.index[0] + pd.Timedelta(days=16)
    cfg = Config.from_dict(dict(FAST, since=str(bars.index[0]), until=str(cut)))
    L = Ledger(d / "l.sqlite")
    run_experiment(bars, cfg, L, d / "runs", run_id="t", log=lambda *a: None)
    return dict(d=d, L=L, cut=cut)


def test_paper_loop_records_then_resolves_and_resumes(trained, bars):
    d, L, cut = trained["d"], trained["L"], trained["cut"]
    s1 = PaperLoop(d / "runs" / "t", L).step(bars[bars.index < cut + pd.Timedelta(days=1)])
    assert s1["mode"] == "simulation-only" and s1["new_predictions"] > 0
    first = L.prediction_frame("paper-t", "ensemble")
    assert (pd.to_datetime(first.time) > cut - pd.Timedelta(minutes=1)).all()        # only after the experiment's data
    open_ = first[first.y.isna()]
    assert len(open_) >= 1 and (pd.to_datetime(open_.label_time) > pd.to_datetime(s1["data_end"])).all()
    # restart from checkpoint with more data: no duplicate decisions, outcomes filled in
    loop2 = PaperLoop(d / "runs" / "t", L)
    s2 = loop2.step(bars[bars.index < cut + pd.Timedelta(days=2)])
    after = L.prediction_frame("paper-t", "ensemble")
    assert after.time.is_unique and len(after) == len(first) + s2["new_predictions"]
    resolved = after[after.y.notna()]
    assert (pd.to_datetime(resolved.label_time) <= pd.to_datetime(s2["data_end"])).all()
    assert s2["outcomes_resolved"] == len(resolved)
    # the same data again adds nothing
    assert PaperLoop(d / "runs" / "t", L).step(bars[bars.index < cut + pd.Timedelta(days=2)])["new_predictions"] == 0


def test_service_queries(trained):
    svc = Service(trained["d"] / "l.sqlite", trained["d"] / "runs")
    ids = [r["run_id"] for r in svc.runs()]
    assert "t" in ids
    r = svc.run("t")
    assert r["status"] == "done" and r["folds"]
    m = svc.metrics("t", "holdout")
    assert {x["model"] for x in m} >= {"base_rate", "ensemble"}
    assert svc.calibration("t", "ensemble")["n"] > 0
    assert len(svc.equity("t", "ensemble", threshold=0.0, cost_bps=5)["points"]) > 0
    assert len(svc.rolling("t", "ensemble", window=50)["points"]) > 0
    assert svc.regimes("t")
    assert isinstance(svc.drift("t"), list)
    wrong = svc.predictions("t", model="ensemble", correct=False, limit=10)
    assert all(p["correct"] == 0 for p in wrong)


def test_service_errors(trained):
    svc = Service(trained["d"] / "l.sqlite", trained["d"] / "runs")
    with pytest.raises(NotFound):
        svc.run("missing")
    with pytest.raises(NotFound):
        svc.calibration("t", "no_such_model")
    with pytest.raises(BadRequest):
        svc.calibration("t", "ensemble", bins=1)
    with pytest.raises(BadRequest):
        svc.predictions("t", limit=0)
    with pytest.raises(BadRequest):
        svc.equity("t", "ensemble", threshold=0.7)
