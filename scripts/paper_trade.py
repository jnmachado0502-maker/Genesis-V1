"""Continuous paper testing. NEVER places orders (no order code exists).

Live (needs internet; Kalshi public API + a public candle source):
  python scripts/paper_trade.py --artifact models/champion.joblib --source bitstamp \
      --ledger paper/ --kalshi --micro --retrain-csv data/btcusd_1m.csv.gz

Replay (offline test of the same code path on historical candles):
  python scripts/paper_trade.py --artifact models/champion.joblib --replay data/btcusd_1m.csv.gz \
      --start 2026-11-20 --end 2026-11-22 --ledger paper_replay/

Summary of any ledger:
  python scripts/paper_trade.py --summarize paper/
"""
import argparse
import json
import pathlib
import sys

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import data, features, live, paper, retrain  # noqa: E402


def make_retrain_fn(csv_path, artifact_path):
    def fn(trader):
        if csv_path is None:
            return
        if str(csv_path).startswith("github:"):
            m = data.fetch_github_mirror(str(csv_path).split(":", 1)[1] or "data/mirror", since="2024-01-01")
        else:
            m = data.load_csv(csv_path)
        rows = features.build_rows(m, features.minute_features(m), ks=trader.ks)
        now = m.index[-1] + pd.Timedelta(minutes=1)
        new, rep = retrain.champion_challenger(trader.art, rows, now)
        trader.trading_enabled = not rep.get("kill_switch", False)
        trader.ledger.append("retrain", {k: str(v) for k, v in rep.items()})
        if new is not trader.art:
            trader.art = new
            retrain.save(new, artifact_path)
        print("retrain:", json.dumps(rep), flush=True)
    return fn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact")
    ap.add_argument("--ledger", default="paper")
    ap.add_argument("--source", default="bitstamp", choices=list(data.SOURCES),
                    help="candle source; bitstamp matches the training data")
    ap.add_argument("--kalshi", action="store_true", help="read live Kalshi quotes/results (public API)")
    ap.add_argument("--micro", action="store_true", help="log order-book/funding/liquidation snapshots")
    ap.add_argument("--min-edge", type=float, default=0.02)
    ap.add_argument("--take-profit", type=float, help="sell when the held side's bid >= this (e.g. 0.80)")
    ap.add_argument("--stop-loss", type=float, help="sell when the held side's bid <= this (e.g. 0.30)")
    ap.add_argument("--exit", choices=["model", "hold"], default="model",
                    help="model (default, chosen on 2025 data): sell only when the bid beats the model's value; hold: always hold")
    ap.add_argument("--retrain-csv", help="CSV to retrain from weekly, or github:<mirror dir>")
    ap.add_argument("--replay")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--summarize")
    a = ap.parse_args()
    if a.summarize:
        print(json.dumps(paper.summarize(a.summarize), indent=1))
        return
    art = retrain.load(a.artifact)
    rule = {k: v for k, v in dict(tp=a.take_profit, sl=a.stop_loss, model=(a.exit == "model") or None).items() if v}
    if a.replay:
        m = data.load_csv(a.replay)
        t = paper.PaperTrader(art, paper.ReplaySource(m), a.ledger, min_edge=a.min_edge, exit_rule=rule)
        t.run_replay(pd.Timestamp(a.start, tz="UTC"), pd.Timestamp(a.end, tz="UTC"))
        print(json.dumps(paper.summarize(a.ledger), indent=1))
        return
    t = paper.PaperTrader(art, data.SOURCES[a.source](), a.ledger,
                          kalshi=live.KalshiPublic() if a.kalshi else None,
                          micro=live.Microstructure() if a.micro else None, min_edge=a.min_edge,
                          exit_rule=rule)
    print(f"paper trading {art['name']} (trained to {art['train_end']}); ledger -> {a.ledger}. Ctrl-C to stop.")
    t.run_live(retrain_fn=make_retrain_fn(a.retrain_csv, a.artifact))


if __name__ == "__main__":
    main()
