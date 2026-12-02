# Audit of the v7 project (`btc_live_data_project.zip`)

v7 had about 200 lines in three files: `btc_research.py`, `experiment.py` and `market_data.py`.
Every finding below was checked by reading the code and, where possible, running it on real
Bitstamp minute data (June to December 2026) in Python 3.13, pandas 3.0 and numpy 2.5.

## Critical (results invalid for Kalshi)

| # | Finding | Evidence | Fix in v8 |
|---|---|---|---|
| 1 | **Wrong settlement target.** v7 predicts `close(minute 14) > open(minute 0)`. Kalshi KXBTC15M resolves YES if the **60-second BRTI average before the close is at least the 60-second average before the open**. The strike is the average over the last minute of the *previous* window. | `btc_research.py` lines 47–56; Kalshi market rules | `settlement.py`: strike = OHLC4 of bar T−1, final = OHLC4 of bar T+14, YES iff `round(F,2) >= round(K,2)` |
| 2 | **Ties resolve NO in v7** (`end > opening`). Kalshi's "at least" means ties resolve YES. | line 56 | `settle()` uses `>=`, tested |
| 3 | **Distance feature measured from the wrong anchor** (open of minute 0 instead of the strike), so `z` and the "normal" baseline are mis-specified. | lines 48–51 | `z` is measured from the strike, with remaining variance `(14−k) + 1/3` minutes to account for the final 60-second average |
| 4 | **`experiment.py` crashes** on current pandas/numpy: `np.split(DataFrame)` returns ndarrays, then `tr[cols]` raises `IndexError`. So the "100 configurations" never ran in this environment. | Reproduced: `IndexError: only integers, slices...` at line 25 | Walk-forward runner uses boolean masks on DataFrames |

## Methodology

| # | Finding | Fix in v8 |
|---|---|---|
| 5 | One chronological split (50/15/15/20%). A single 15% validation block picks among 100 configs, so the winner is mostly noise. | 6 walk-forward folds (2023–2025, six-month test blocks), trailing training windows, 1-day embargo, and an untouched 2026 holdout evaluated once with a lock file |
| 6 | No uncertainty estimates. Differences of 0.0003 in Brier were treated as wins. | Day-block bootstrap CIs on every comparison; the 1-SE rule prefers simpler models |
| 7 | 100 configs, but only logistic and sklearn GBDT, with no XGBoost, LightGBM or ensembles. | Logistic, HistGradientBoosting (the LightGBM algorithm), monotone GBDT, calibrated and per-minute variants, 6 feature sets, 3 training windows, mean/logit/stacked ensembles. XGBoost and LightGBM backends plug in automatically when installed (they were **not** installed in the build environment; see README) |
| 8 | No fees, spreads or profitability. | `backtest.py` applies the Kalshi taker fee `0.07·P·(1−P)` (rounded up to the cent, or exact) and a quoted spread, one contract per window |
| 9 | The baseline was the raw normal model, so ML "wins" could just be recalibrating volatility. | Three baselines: raw random walk, per-minute calibrated, and calibrated with the de-noised bar-average price (`baseline_cal2`, the primary reference) |
| 10 | Zero-volume filler candles were treated as real prices. | `stale` flag. Windows whose strike or final bar is stale, or with more than 3 stale bars, are excluded from labels |
| 11 | `features()` keeps only `minute < 15`, so its self-test checks causality only on synthetic data with a single perturbation. | Causality tests perturb the future in price *and* volume and compare every feature. A separate test checks that the live single-row path equals the batch path |

## Engineering

| # | Finding | Fix in v8 |
|---|---|---|
| 12 | The live collector only appends candles. There is no live prediction, Kalshi data, paper ledger or retraining. | `paper.py`: live and replay paper trader, Kalshi public quotes and results, CSV ledgers, weekly champion/challenger retrain, kill switch |
| 13 | Coinbase is used live, but training data had no defined source. | Training and default live source are both Bitstamp, a BRTI constituent. Coinbase and Kraken are also available |
| 14 | Order-book imbalance, liquidations and funding are absent. | Logged live via public Coinbase and OKX endpoints for future training. They are not in the models, because no historical source was reachable (documented) |
| 15 | Unpinned dependencies and no tests. | `requirements.txt` and a pytest suite (settlement, fees, causality, walk-forward embargo, Kalshi parsing, paper replay, and a no-order-code guard) |

## What v7 got right
- Read-only design with no order code.
- It warns that the synthetic self-test is not market evidence and that joblib files must be trusted.
- Volatility-normalized features and a normal-model baseline are sensible starting points.
- Rerun on real data, v7's own per-minute runner almost always picked the normal baseline over its ML models. That was an honest early signal that the ML added little, and it agrees with v8's findings.
