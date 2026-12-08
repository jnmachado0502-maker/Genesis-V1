import json

import numpy as np
import pytest
import sklearn

from adaptive_lab import checkpoints
from adaptive_lab.ledger import Ledger


def test_every_prediction_including_wrong_ones(tmp_path):
    L = Ledger(tmp_path / "l.sqlite")
    L.start_run("r", {"a": 1})
    rows = [dict(run_id="r", model="m", time=f"2024-01-01 00:{i:02d}:00+00:00", label_time="x", phase="holdout", fold=0,
                 regime="sideways", p_up=p, y=y, ret=0.001) for i, (p, y) in enumerate([(0.6, 1), (0.6, 0), (0.4, 0), (0.4, 1)])]
    L.add_predictions(rows)
    assert len(L.predictions("r", limit=100)) == 4
    wrong = L.predictions("r", correct=False)
    assert len(wrong) == 2 and all(w["correct"] == 0 for w in wrong)
    assert len(L.predictions("r", correct=True)) == 2
    L.finish_run("r", "failed", "boom")
    assert L.run("r")["status"] == "failed" and L.run("r")["error"] == "boom"


def test_paper_outcomes_filled_later(tmp_path):
    L = Ledger(tmp_path / "l.sqlite")
    L.add_predictions([dict(run_id="p", model="m", time="t1", label_time="t2", phase="paper", fold=-1, p_up=0.7)])
    assert L.predictions("p")[0]["y"] is None
    L.resolve_predictions("p", [("t1", 0.0, -0.002)])
    r = L.predictions("p")[0]
    assert r["y"] == 0.0 and r["correct"] == 0 and r["ret"] == -0.002


def test_checkpoint_roundtrip_and_tamper_detection(tmp_path):
    p = tmp_path / "c" / "m.joblib"
    meta = checkpoints.save({"w": np.arange(3)}, p, model="m")
    obj, m2 = checkpoints.load(p)
    assert obj["w"].tolist() == [0, 1, 2] and m2["sha256"] == meta["sha256"]
    with open(p, "ab") as f:
        f.write(b"x")
    with pytest.raises(checkpoints.CheckpointError, match="checksum"):
        checkpoints.load(p)


def test_checkpoint_version_mismatch(tmp_path):
    p = tmp_path / "m.joblib"
    checkpoints.save([1], p)
    meta = json.loads(p.with_suffix(".json").read_text())
    meta["sklearn"] = "0.0.1"
    p.with_suffix(".json").write_text(json.dumps(meta))
    with pytest.raises(checkpoints.CheckpointError, match="scikit-learn"):
        checkpoints.load(p)
    assert checkpoints.load(p, verify=False)[0] == [1]


def test_missing_checkpoint(tmp_path):
    with pytest.raises(checkpoints.CheckpointError):
        checkpoints.load(tmp_path / "none.joblib")
