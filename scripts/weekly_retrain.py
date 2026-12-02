"""Weekly champion/challenger retrain on the newest Bitstamp history (GitHub Actions).

Refits the fixed research config, promotes it only if it is not worse than the
current champion and the baseline on recent unseen windows (btc15m.retrain),
then re-exports docs/model.json for the website.
"""
import json
import pathlib
import sys

import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from btc15m import data, features, livecal, retrain  # noqa: E402
from export_model_js import export  # noqa: E402


def main():
    champ_path = ROOT / "models" / "champion.joblib"
    champ = retrain.load(champ_path)
    m = data.fetch_github_mirror(str(ROOT / "data" / "mirror"), since="2022-01-01")
    try:
        recent = data.BitstampSource().recent(1600)
        m = data.normalize(pd.concat([m, recent])[lambda d: ~d.index.duplicated(keep="last")]
                           .sort_index().drop(columns="stale").reset_index(names="timestamp"))
    except Exception as e:
        print("bitstamp REST skipped:", e)
    rows = features.build_rows(m, features.minute_features(m), ks=tuple(champ["ks"]))
    now = m.index[-1] + pd.Timedelta(minutes=1)
    new, rep = retrain.champion_challenger(champ, rows, now)
    rep["data_end"] = str(now)
    log = ROOT / "monitor" / "retrain_log.jsonl"
    log.parent.mkdir(exist_ok=True)
    with open(log, "a") as fh:
        fh.write(json.dumps(rep, default=str) + "\n")
    print(json.dumps(rep, indent=1, default=str))
    promoted = new is not champ
    if promoted:
        retrain.save(new, champ_path)
    # learn from live mistakes: confidence correction from real Kalshi outcomes
    led_path = ROOT / "monitor" / "ledger.csv"
    if promoted or not led_path.exists():
        cal = dict(adopted=False, reason="new champion: needs fresh live history" if promoted else "no live history yet")
    else:
        cal = livecal.fit_live_calibration(pd.read_csv(led_path), now)
    cal["fitted"] = str(pd.Timestamp.now(tz="UTC").floor("s"))
    (ROOT / "models" / "live_calibration.json").write_text(json.dumps(cal, indent=1))
    with open(log, "a") as fh:
        fh.write(json.dumps({"live_calibration": cal}, default=str) + "\n")
    mj = export(new)
    mj["live_calibration"] = cal
    (ROOT / "docs" / "model.json").write_text(json.dumps(mj, separators=(",", ":")))
    print("live calibration:", json.dumps(cal), "| promoted:", promoted)


if __name__ == "__main__":
    main()
