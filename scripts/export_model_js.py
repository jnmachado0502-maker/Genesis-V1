"""Export a trained artifact to docs/model.json so the website can run the model
in the browser (docs/engine.js). Supports HistGradientBoosting and logistic
regression configs, plus the baseline_cal2 market-proxy model.

  python scripts/export_model_js.py --artifact models/champion.joblib --out docs/model.json
"""
import argparse
import json
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import retrain  # noqa: E402


def export(art) -> dict:
    sk = art["model"].m  # pipeline.Fitted -> models.SkModel
    cols = list(sk.cols)
    out = dict(name=art["name"], features=cols, ks=art["ks"], train_start=art["train_start"],
               train_end=art["train_end"], created=art["created"])
    est = sk.m
    if sk.family == "hgb":
        trees = []
        for it in est._predictors:
            nd = it[0].nodes
            trees.append([[int(n["feature_idx"]), float(n["num_threshold"]), int(n["left"]), int(n["right"]),
                           int(n["is_leaf"]), float(n["value"]), int(n["missing_go_to_left"])] for n in nd])
        out.update(kind="hgb", init=float(np.ravel(est._baseline_prediction)[0]), trees=trees)
    elif sk.family == "logistic":
        sc, lr = est.steps[0][1], est.steps[1][1]
        out.update(kind="logistic", mean=sc.mean_.tolist(), scale=sc.scale_.tolist(),
                   coef=lr.coef_[0].tolist(), intercept=float(lr.intercept_[0]))
    else:
        raise SystemExit(f"cannot export family {sk.family}")
    b = art["baseline"].m  # models.BaselineCal2
    out["baseline"] = dict(cols=list(b.cols), per_k={str(k): dict(coef=m.coef_[0].tolist(), intercept=float(m.intercept_[0]))
                                                     for k, m in b.m.items()})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", default="models/champion.joblib")
    ap.add_argument("--out", default="docs/model.json")
    a = ap.parse_args()
    d = export(retrain.load(a.artifact))
    pathlib.Path(a.out).write_text(json.dumps(d, separators=(",", ":")))
    print(f"wrote {a.out}: {d['kind']}, {len(d['features'])} features, {len(d.get('trees', []))} trees")


if __name__ == "__main__":
    main()
