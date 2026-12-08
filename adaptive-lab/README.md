# Adaptive BTC Research Lab

A research application that asks one question honestly:

> **Can adaptive machine learning predict the direction of Bitcoin over the next 15 minutes better than simple
> statistical baselines, on data it has never seen?**

It is a **simulation-only** research tool. There is no order routing, no exchange credential handling and no
execution code anywhere in this project. Every "return" is a paper calculation.

**Headline result** ([RESULTS.md](RESULTS.md), real data 2022-01 → 2026-12, 166,111 decisions): simple statistical
models (momentum and logistic regression) show a statistically detectable but tiny edge on 3.7 years of
walk-forward validation, about 52.3% accuracy. **The adaptive/online models did worse than the base rate.** On the
locked 90-day hold-out, **no model is distinguishable from the base rate.** The best gross edge (~0.1–0.25 bps
per trade) is 40–100× smaller than a 10 bps trading cost.

To view the published run in the dashboard without re-running it (the slim ledger has every hold-out prediction
of every model, plus all metrics and drift events):

```bash
gunzip -k results/ledger.sqlite.gz
AL_DB=results/ledger.sqlite AL_RUNS=results uvicorn adaptive_lab.api:app --port 8000
```

---

## What it does

| Requirement | Where |
|---|---|
| Online learning that adapts to changing markets | `models/online.py`: SGD logistic with exponential forgetting and online feature scaling; incrementally trained neural net (`partial_fit` on mini-batches of resolved labels); sliding-window gradient boosting refit on the most recent resolved samples |
| Market-regime detection (trending / sideways / volatile) | `features.py::RegimeDetector`: causal rules whose thresholds are learned on training data only |
| Several architectures compared | base rate, momentum logit, L2 logistic regression (statistical baselines); histogram gradient boosting; MLP neural net with time-ordered early stopping; the three online models; LightGBM/XGBoost are picked up automatically if installed |
| Ensemble that rates its members' reliability | `ensemble.py`: Hedge / exponential weights on each member's discounted log loss on already-resolved labels, plus per-member rolling log loss, accuracy and calibration error; reports a disagreement-based uncertainty |
| Degradation and distribution-shift detection | `drift.py`: Page-Hinkley on each model's log loss, a windowed Hoeffding test on the ensemble's loss, PSI feature shift vs the training distribution, and "significantly worse than the base rate" degradation alerts |
| Chronological walk-forward validation, no look-ahead, no leakage | `walkforward.py`: expanding-window folds, an embargo so training labels were known before each fold starts, online updates only when a label's time has passed, and a locked final hold-out that nothing is tuned on |
| Every simulated prediction recorded, wrong ones included | `ledger.py`: SQLite `predictions` table with one row per model per decision, outcome, `correct` flag and regime |
| Accuracy, calibration, uncertainty, returns after costs, drawdowns | `evaluation.py`: accuracy with day-block bootstrap CIs, log loss and Δ vs base rate with CIs, Brier, ECE, AUC, reliability tables, uncertainty-error correlation, long/short/flat strategy after costs with Sharpe, max drawdown and CI, per-regime breakdown |
| Browser dashboard | `frontend/`: React 19, bundled to one file, served by the API |
| Tests, reproducible runs, checkpoints, error handling | `tests/` (57 tests; the 2 API tests skip where FastAPI is absent), YAML configs + seeds + data fingerprint per run, SHA-256-verified joblib checkpoints, failed runs recorded with their traceback, JSON error responses |

## Install

```bash
cd adaptive-lab
python -m venv .venv && source .venv/bin/activate      # Python 3.11+ (tested on 3.13)
pip install -r requirements.txt
python -m pytest -q                                    # about 20 s
```

The dashboard is already built (`frontend/dist/app.js`). Only if you change `frontend/src/` do you need to rebuild:

```bash
cd frontend && npm install && npm run build
```

## Run an experiment

```bash
# full experiment: 2022-01 → today on the CC-licensed Bitstamp mirror (clones ~100 MB on first run)
python -m adaptive_lab.run --config configs/default.yaml --source bitstamp_mirror

# faster smaller run
python -m adaptive_lab.run --config configs/quick.yaml --source bitstamp_mirror

# your own 1-minute OHLCV file (CSV with a unix-seconds `timestamp` column, or a pickled DataFrame)
python -m adaptive_lab.run --config configs/default.yaml --source csv --csv path/to/minutes.csv

# pipeline check on synthetic random-walk data (the results are meaningless by design)
python -m adaptive_lab.run --config configs/quick.yaml --source synthetic
```

Each run writes `runs/<run_id>/results.json`, per-fold and final checkpoints in `runs/<run_id>/checkpoints/`,
and every prediction to `runs/ledger.sqlite`. The run id ends with a hash of the config. The config, a data
fingerprint (row count, range, sampled-price hash) and the seed are stored with the run, so it can be
reproduced exactly; `tests/test_walkforward.py::test_reproducible` checks this.

## Dashboard

```bash
uvicorn adaptive_lab.api:app --port 8000          # env: AL_DB, AL_RUNS, AL_FRONTEND
# open http://127.0.0.1:8000
```

The dashboard shows the following:
- the out-of-sample verdict;
- a model table with confidence intervals (validation and hold-out);
- log loss vs the base rate;
- a reliability diagram;
- equity and drawdown after adjustable costs and thresholds;
- rolling log loss;
- regime breakdown and ensemble weights per fold;
- drift events;
- the full prediction ledger, filterable to incorrect predictions;
- the paper loop's status.

API: `GET /api/health`, `/api/runs`, `/api/runs/{id}`, `/metrics`, `/calibration`, `/equity`, `/rolling`,
`/regimes`, `/drift`, `/predictions?model=&phase=&correct=false&limit=&offset=`, `/api/live/status`.
Interactive docs at `/docs`.

A read-only copy of the published run is hosted with the Genesis site at `docs/lab/` (no server needed). It was built by
`python scripts/export_static.py --run real-15m-v2 --db results/ledger.sqlite --runs results --out ../docs/lab/data`.
It only shows what was exported, and the cost box is fixed.

## Paper (forward) loop

```bash
python -m adaptive_lab.live --run <run_id> --source bitstamp_mirror --interval 3600
python -m adaptive_lab.live --run <run_id> --source csv --csv minutes.csv --once
```

The loop starts from the run's `latest` checkpoints and only makes decisions after the experiment's data ends.
It writes each prediction to the ledger before its outcome exists, fills in the outcome after the label time,
and updates the online models and ensemble only then. After every step it checkpoints its full state, so a
restart resumes without duplicate decisions. Errors are retried with back-off and recorded in `live_state`.

## Validation protocol

```
2022-01 ───── training only ───── 2023-01 ─ fold ─ fold ─ … ─ fold ─┬─ locked hold-out (last 90 days)
                                            30-day validation folds │  nothing is chosen here
```

* A decision is made every 15 minutes, using features computed from bars at or before *t*. The label is the
  sign of the log return from *t* to *t+15*, and it becomes known at *t+15*.
* At each fold start *a*, batch models are refit on samples with `label_time ≤ a − embargo` (embargo = 15 min by
  default). Online models were warm-started once and from then on only learn from labels whose time has passed.
  The same holds for the ensemble weights and the drift detectors.
* The regime thresholds and the PSI reference are fit on each fold's training data.
* **Selection:** the model with the lowest validation log loss and its best trading threshold are chosen on the
  validation folds only, then reported on the hold-out.
* Gap-filled (stale) bars are never used as a decision time or as a label.
* Tests that guard this:
  - `test_no_lookahead_changing_the_future_changes_no_past_prediction` rewrites all prices after a time *T*
    and checks that every prediction made at or before *T* stays bit-for-bit identical;
  - `test_online_models_learn_only_after_label_time` checks, with a spy model, that at every decision it had
    learned exactly the labels resolved by then;
  - `test_embargo_training_labels_known_before_fold`;
  - `test_features_are_causal`.

## Data sources and licences

| Source | Use | Licence / terms |
|---|---|---|
| `ff137/bitstamp-btcusd-minute-data` (GitHub mirror) | default for experiments and the paper loop | History to 2025-01-07: CC BY-SA 4.0 (Kaggle "Bitcoin Historical Data", Zielak). Daily updates: CC BY 4.0. Attribution required; derived datasets under BY-SA must keep that licence. |
| Your own CSV | any | your responsibility |
| Coinbase Exchange public candles (`--source coinbase_public`) | optional, near-real-time paper loop | **Disabled by default.** Coinbase's API terms do not explicitly address machine-learning use, so you must review them and pass `--accept-terms`. |
| Synthetic random walk | tests only | never used for reported results |

Nothing is scraped from restricted sites.

## Unresolved limitations (read before trusting anything)

1. **Market efficiency.** 15-minute BTC direction is close to a coin flip. With realistic costs, small edges in
   probability quality do not become profitable trades. The dashboard always shows the base rate beside each model.
2. **One venue, one asset.** Bitstamp trades are a subset of global BTC volume. There is no order book, funding
   or cross-venue information, which is where any short-horizon information would most likely be.
3. **Cost model.** A flat round-trip cost (default 10 bps) charged per 15-minute trade. There is no slippage
   model, no market impact, and no maker/taker distinction. Real retail costs are often higher.
4. **Selection bias.** Choosing the best of 9 models and 3 thresholds on validation inflates validation results.
   That is why the hold-out exists. But it is a single 90-day period, so it is one draw, and a different 90 days
   could rank the models differently.
5. **Confidence intervals.** Day-block bootstrap assumes days are roughly independent. Volatility clustering
   across days makes the intervals somewhat too narrow.
6. **Regime labels are rules, not a learned model.** They are useful for slicing results, but they are not
   validated as predictive states.
7. **Drift detectors raise alerts; they do not retrain on their own.** Adaptation comes from the online models
   and the ensemble weights. Detector thresholds were set by judgement, not tuned, and false alarms are
   expected on volatile weeks.
8. **The online neural net and the sliding-window GBM are approximations.** They update in mini-batches or on a
   refit schedule, not after every single label.
9. **Paper loop latency.** The default licensed source updates daily, so paper predictions are made after the
   fact (still strictly out-of-sample). Near-real-time needs a source you are licensed to use.
10. **Checkpoints are pickles (joblib).** They are SHA-256 verified, but you should only load checkpoints you
    created yourself.
11. **Not tested:** deep sequence models (LSTM/Transformer). PyTorch was not available in the build environment.
    LightGBM/XGBoost are optional and were not available either, so the GBM results use scikit-learn's
    histogram GBM.
12. **No real-money execution exists, and none should be added on the basis of these results.**
