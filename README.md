# btc15m-kalshi (v8)

A research and **paper-testing** toolkit for Kalshi's 15-minute Bitcoin market,
**KXBTC15M**: "BTC price up in next 15 mins?".

> **No real-money trading.** The repository contains no code that places, changes
> or cancels orders, and none that handles API keys. A test (`tests/test_live_and_paper.py::test_no_order_or_credential_code`)
> fails the build if any order or credential code appears.

## Round 5 (2026-12-05): scalping (buy a side, sell it back before the close)

**Data.** Kalshi's real 1-minute yes bid/ask candles for **3,193 windows** (Nov 1 – Dec 5,
`scripts/kalshi_candles.py`, workflow `scalp-data`), Kalshi's strike and result for each, and
Bitstamp+Coinbase BTC minutes.

**Simulator** (`scripts/scalp_study.py`):
- Buy at the ask at a minute close, paying the taker fee.
- A resting take-profit sell fills only if the bid trades at least 1¢ *through* it.
- Stops sell 1¢ below the stop level. If a minute touches both the stop and the target, the stop is counted
  first.
- Time stops sell at the closing bid.
- Anything still held settles at $1 / $0.
- **540 rules in 6 families:** price band → fixed target (yours), Kalshi lagging BTC, BTC momentum bursts,
  fading big Kalshi swings, and EMA trend. Each family picks its rule on earlier days and is scored on the next
  day (25 test days).

**Your rules (pre-specified, so every window is out of sample):**

| rule | scalps | win rate | per contract after fees |
|---|---|---|---|
| buy the side at 30–37¢, sell at 70¢, no stop | 2,671 | 46% | **−3.1¢** |
| same, 15¢ stop | 2,671 | 33% | −5.0¢ |
| buy at 50–57¢, cash out at 65¢ | 2,308 | **79%** | −5.6¢ |
| buy at 55–62¢, cash out at 70¢ | 2,519 | **80%** | −5.0¢ |

A **high win rate is not a profit.** The cash-out-at-65–70¢ scalps win about 4 in 5, much like the 20-out-of-23
someone reported, yet still lose: the 1-in-5 losers ride to $0. Twenty-three trades can't tell these apart
(95% range for a 20/23 hit rate: 66–97%).

**Walk-forward by family:** momentum −4.7¢ and −4.9¢ per trade, fade −4.0¢, EMA −6.1¢ (all significantly
negative). Lag −3.1¢ (29 trades). Band +1.9¢ (313 trades, 95% CI −$11 to +$24).

**Shipped as an experiment: the momentum scalp** (`btc15m/scalp.py`, site panel ⚡ Scalp). At a minute close
(minutes 1–12), buy a side priced **25–40¢** when BTC's 3-minute move toward it is **≥ 0.5σ**. Rest a limit sell
at the target (65/70/75/80¢; 70¢ by default). If it never fills, hold to the close. No stop.
- With a 70¢ target: 818 scalps, 50% hit, −0.1¢ per contract (95% CI −$23 to +$21).
- With an 80¢ target: +0.8¢ per contract.

This is **break-even, not an edge**. The momentum filter is the one consistent finding: it turns the −3.1¢
unfiltered scalp into roughly zero. Its settings were chosen after seeing these windows, so **the monitor now
paper-trades it every window on Kalshi's real prices** (`scalp_*` ledger columns, `trades.scalp` in
`docs/live.json`). That live record is the real test.

### Round 5c: the scalp lab, a self-running learning loop

The user asked for the system to keep learning until it finds profitable scalps, ideally ones that win 85–90%
of the time. Searching the same history over and over always "finds" a winner by luck, so the lab only trusts
results on data a rule has never seen.

**Daily learning run.** `scripts/scalp_search.py` runs as workflow `scalp-learn`, started daily by the monitor
around 05:00 UTC, with cron as a backup. Each run does three things.

1. **Forward test.** Every registered rule is re-run on the windows that closed *after* it was registered.
   The monitor saves Kalshi's real 1-minute bid/ask (`monitor/kalshi_candles.csv`) and the BTC index minutes
   (`monitor/btc_1m.csv`) for every window. Promotion requires all of the following:
   - at least 100 forward scalps;
   - a day-bootstrap lower bound on profit per scalp after fees above zero, at a Bonferroni-corrected level over
     every rule ever forward-tested;
   - for the high-win track, a forward win rate of at least 80% (the 80–85% goal; changed from 85% on Dec 5).

   A rule is retired once it has at least 60 forward scalps and its forward 95% upper bound is below zero.
2. **Search.** Each run tries about 950 rules: random rules, mutations of the best current ones, and rules
   biased toward small targets for the 85% track. A rule has these parts:
   - a price band;
   - 1/3/5-minute BTC momentum;
   - EMA trend and 15-minute trend, each agreeing or against;
   - a pattern: rejection behind, failed break behind, room ahead, or no rejection ahead;
   - entry minutes;
   - a fixed or relative target;
   - an optional stop.

   A rule is registered only if it is profitable after fees on older history *and* separately on the last
   7 days. The high-win track also requires at least 80% wins on both.
3. **Publish.** It writes the memory (`monitor/scalp_registry.json`) and the website feed (`docs/scalp_lab.json`).
   The ⚡ Scalp panel runs the champion rule, or the baseline while there is none. All rule checks live in
   `btc15m/scalplab.py`, and `docs/engine.js` has a parity-tested `scalpEntry`.

**80%+ wins mode** (site toggle). The lab keeps the least-losing rule that wins at least 80% of scalps over
all history, chosen once and then forward-tracked on every later window. The first pick buys the 75–85¢ side
on a 1.5σ 1-minute move with the EMA trend against it, at minutes 1–4, and sells at entry +8¢. Over 220 past
scalps it won 90% but averaged −2.3¢ per scalp after fees. It is shown because it was asked for, with those
numbers next to it.

**Every-second checks** (site default since Dec 5, user's choice). The site re-checks the rule every second on the
minute bar that is still forming, built from live 1-second trades. A signal stays up for 30 s. All lab results are
for minute-close checks, so every-second entries are **untested**. To make them testable, the monitor now saves a
1-second record of every window: Kalshi ask/bid from who paid what, taker volume, and the BTC last trade, in
`monitor/seconds/DATE/HHMM.csv.gz`. Once about 1,000 windows exist, every-second rules join the lab.

**More readings and a call feed** (Dec 5). Rules can now also require **Kalshi price momentum**: the side's
price up or down at least 2¢ over the last 2 minutes. They can also require a **volatility regime**: fast
(≥ 1.5× usual) or calm (≤ 0.8×). The monitor scores every call the site's two rules make (Best, 80%+) on
Kalshi's real prices and appends it to `monitor/scalp_calls.csv`. The last 24 hours and the latest calls appear
in the ⚡ Scalp panel. The feed is seeded with the last 72 hours of calls, computed on Kalshi's recorded prices.

**Your-scalps tracker** (site). Every scalp tracked with *Track my scalp* is scored when it cashes out, stops or
settles, against the 80–85% goal. It is stored in that browser.

**Starting point.** The 85% track, before any forward data: of 605 historical rules that won at least 85% of
their scalps, only 3 were profitable after fees (0.5%, about what luck produces). On average they lost
4.9¢ per scalp. Small targets win often, but one loss costs 10–15 wins.

### Round 5e: Active mode, 2–5 calls a window (user's request)

The user asked for at least 2 and at most 4–5 scalp calls in every 15-minute window. Looking back after the fact,
66% of windows had a side that could be bought at 50¢ or less and later reached 70¢, so opportunities exist. The
problem is spotting them as they happen.

`scalplab.ACTIVE` is the site's **Active** mode. It buys any side at 30–70¢ while BTC's last minute moves toward
it, and sells at 70¢, or at the bid after 2 minutes. It allows up to 5 calls a window, one position at a time
(`simulate_multi`). Over 8,069 past scalps it called **2.5 times a window** (at least once in 95% of windows) and
won 42%. It averaged **−4.6¢ per scalp after fees** (95% range −4.9 to −4.3¢), about −12¢ per window per contract.

Stricter versions called less often and lost less, but every version lost:

| version | calls per window | per scalp |
|---|---|---|
| 35–65¢, with BTC momentum filters | 1.0 | −4.1¢ |
| 35–65¢, with BTC momentum filters | 1.5 | −4.0¢ |

The mode is shown with those numbers beside it. The monitor scores its calls in the live feed as rule `active`.

### Round 5d: speed scalps (rejected)

`scripts/seconds_backfill.py` (workflow `seconds-backfill`) pulled a 1-second record of **817 windows** from
Nov 25 to Dec 5. Each record has every Kalshi trade (who paid the ask, who sold at the bid) and every Kraken
BTC trade; Kraken is one of the exchanges in Kalshi's index. `scripts/speed_study.py` then checked two things.

**Does Kalshi lag BTC?** No. Across 47,484 sharp BTC bursts (≥ 2σ in 5 seconds), Kalshi's mid moved
**5.4¢ in the same direction during those same 5 seconds**. Over the next 1–30 seconds it moved −0.03¢ to
−0.28¢, a slight give-back rather than any catch-up. A gap between fair value and Kalshi closes by less than 1.3%
within a minute, which means the gap is noise in the BTC-based fair value, not Kalshi being slow. Kalshi's market
makers react within the same second.

**Speed scalps.** 232 rules tested: buying on a fair-value gap or on a BTC burst, entering 1–2 seconds later,
and exiting after 5–120 seconds or at a +3/5/10¢ target. **None** had a positive average. Walk-forward over 8 days:
1,059 scalps, 45% won, **−2.8¢ per scalp** (95% CI −$46.40 to −$11.00).

### Round 5b: a scalp trigger that uses every candle reading (rejected)

`scripts/scalp_ml.py` turns every (window, minute 1–12, side) into a candidate scalp. Each candidate carries
all 59 chart readings from `btc15m/features.py`, plus EMA 9/21, RSI 14, flip σ, fair value vs ask, and Kalshi's
price, spread and 1–3-minute changes. The chart readings include momentum from 1 minute to 1 day, ceilings and
floors at 15 min / 1 h / 4 h / 1 day, touches, **rejections**, **failed breakouts**, breakouts, wicks, volume
surprises, flow proxies, round numbers and time of day. All readings are oriented toward the side being bought.
A gradient-boosted model predicts each scalp's profit after fees, walk-forward by day. A scalp is taken when
the predicted profit clears a threshold, and that threshold is also picked on earlier days.

| target | candidates | taken blindly | model, walk-forward | 95% CI |
|---|---|---|---|---|
| sell at 70¢ (entries 20–60¢) | 33,228 | −3.5¢ | **−6.2¢ per scalp** (627 scalps, 48% won) | −$59.86 to −$20.79 |
| sell at 65¢ (entries 20–55¢) | 28,877 | −3.9¢ | −4.3¢ (590 scalps, 52% won) | −$38.76 to −$12.84 |
| sell at entry +15¢ (entries 20–80¢) | 48,307 | −5.1¢ | −5.6¢ (256 scalps, 71% won) | −$30.21 to −$0.69 |

The model's predictions don't sort good scalps from bad ones out of sample. For the 70¢ target, the top fifth
of predicted scalps earned −3.9¢ and the bottom fifth −2.5¢. With 69 readings it fits noise in past windows.
**So the site does not trigger scalps on every reading.** The ⚡ Scalp panel lists them as a "chart check"
(✓ for / ✗ against the side) next to each signal, for context.

## Round 4 (2026-12-04): chart reading, order book and tape, and an order-flow test

**Site.**
- A reading strip with these fields: closes in, spot vs target, **60-second average vs target**, UP/DOWN prices,
  **flip needs** (σ distance with CONTESTED / LEANING / STRONG / LOCKED), volatility in $/min, EMA 9/21 + RSI 14
  momentum, and 60-second taker flow.
- On the chart: EMA 9/21, an RSI pane, and the rolling 60-second average on the 1s view.
- An **Order book & tape** panel. *BTC spot* shows Bitstamp's live book plus every trade with its aggressor side.
  *Kalshi* shows the UP ladder, depth and trade tape.
- Kalshi refuses browser requests: its API answers 403 to any request with a web-page `Origin`, checked from
  GitHub Actions. The Kalshi view therefore needs the optional read-only relay in [`relay/`](relay/README.md), a
  Cloudflare Worker that allows only GET requests to KXBTC15M public paths. Once the relay is connected, the
  live book prices also drive the What to do box.

**Order-flow test.** `scripts/kalshi_flow.py` (workflow `kalshi-flow`) pulled Kalshi's public trades for the
last 2 minutes before every decision in 3,061 live windows: about 5,700 trades per decision and about 1.2M
contracts per window. `scripts/flow_study.py` asked whether taker imbalance (who pays the ask), volume or
trade-vs-quote prices add anything to Kalshi's own price. It used a walk-forward over 24 test days.

| added to Kalshi's price | log loss vs Kalshi (95% CI) | 2¢-edge paper P&L |
|---|---|---|
| nothing (recalibrated) | +0.00018 (−0.00169 to +0.00206) | −$2.81 / 35 trades |
| last-30s flow | +0.00058 (−0.00149 to +0.00262) | −$7.60 / 267 |
| last-60s flow | +0.00037 (−0.00163 to +0.00238) | −$0.45 / 146 |
| last-120s flow | +0.00045 (−0.00178 to +0.00267) | +$11.34 / 422 (CI −$5.99 to +$28.00) |
| all flow features | +0.00166 (−0.00066 to +0.00410) | −$4.21 / 610 |
| all flow + Genesis model | +0.00187 (−0.00070 to +0.00456) | −$14.72 / 759 |

**Rejected.** Order flow does not predict the result beyond Kalshi's price; every variant is slightly worse and
all confidence intervals include zero. The flow is shown on the site as context only and doesn't change signals.
The monitor now logs flow for every window (`imb_60s`, `imb_180s`, `vol_*` in the ledger), so the test can be
re-run as data grows.

## Round 3 (2026-12-03): what changed, and what didn't work

Everything below was tested on the live ledger: 3,007 real KXBTC15M windows (Nov 1 to Dec 3, 2026) with
Kalshi's actual bid/ask, strike and official result. Each window was scored only by models fitted on earlier days.

**Kept: Bitstamp + Coinbase composite candles** (`btc15m.data.composite`, used by the monitor and the website).
Kalshi settles on CF Benchmarks' multi-exchange BRTI index, and the model had been fed Bitstamp alone. The model
was held fixed (pre-November artifact) and only its price feed was changed (`scripts/composite_study.py`, 6,016
decisions at minutes 5 and 10):

| feed | model log loss | vs Bitstamp (95% CI, day bootstrap) | proxy label = Kalshi result |
|---|---|---|---|
| Bitstamp (before) | 0.49069 | – | 97.84% |
| Coinbase | 0.48891 | −0.00178 (−0.00444 to +0.00044) | 97.44% |
| **Bitstamp + Coinbase** | **0.48889** | **−0.00180 (−0.00372 to −0.00033)** | **98.01%** |
| Kalshi's own price | 0.48589 | | |

This closes about 37% of the model's gap to Kalshi's price. It is still behind Kalshi. Trading P&L did not change
significantly (every variant stayed within noise of zero).

**Rejected (did not beat Kalshi out of sample; `scripts/market_study.py`, 23 walk-forward test days):**
- *Blending the model with Kalshi's price* (per-minute logistic on both logits): +0.00039 log loss vs Kalshi alone
  (95% CI −0.00181 to +0.00245). Kalshi's price already contains what the model knows.
- *Recalibrating Kalshi's price* (favourite/long-shot correction): +0.00025 (CI −0.00170 to +0.00212). Kalshi's
  80–90¢ contracts won 79.7% of the time vs 85.3% priced, but trading that lost money after fees out of sample.
- *A larger minimum edge*, chosen each day on earlier days only: model −$6.63 over 452 trades, blend −$5.50 over
  293 trades (CIs include zero). The best fixed edge in hindsight (6¢, +$2.88) is not evidence.
- *Resting limit orders (maker, no fee) instead of paying the ask*: with a conservative fill rule (filled only if
  the price later trades through), every variant lost heavily (e.g. −$156 over 746 fills at a 2¢ edge).
  Limit orders mostly fill when the price is moving against you. Real fills can't be measured without Kalshi trade
  data, so this is unresolved, not proven.

**Other changes:** the site now has a Kalshi Pro button and boxes to type Kalshi Pro's real Yes/No prices, which the
What to do box then uses instead of estimates. Bars on the site are the Bitstamp+Coinbase average; live ticks still
come from one exchange and are shifted by the median gap of the last five bars.

**Not done yet:** the model is still *trained* on Bitstamp-only history (2022–2026). Retraining on a composite history
needs years of Coinbase minutes (about 7,700 API calls), which is the next step.

## Bottom line (as of 2026-12-02)

**Update: tested against Kalshi's real prices.** The monitor scored every window from 2026-11-02 to
2026-12-02 (2,923 windows) with a model trained only on data before November, against Kalshi's actual
bid/ask and official results:

| | log loss (lower = better) |
|---|---|
| Kalshi's own price at minute 5 / 10 | **0.5702 / 0.3994** |
| Genesis model at minute 5 / 10 | 0.5722 / 0.4061 |

- **Kalshi's prices were at least as accurate as the model.** At minute 10 Kalshi was significantly better
  (+6.7×10⁻³, 95% CI +1.8 to +11.1). Blending the model into Kalshi's price added nothing out of sample.
- **Paper trading at Kalshi's real asks with fees** (minutes 5 and 10, 2¢ margin): **−$5.96 over 1,412
  trades (95% CI −$35 to +$22): break-even, no edge.**
- **Minute 0 isn't tradable.** Kalshi's book is empty at the open; the first real quote, a minute later,
  already reflects that minute. Scored that way, minute-0 trades lost $59.78 over 2,155 trades. Entries are
  now allowed only at minutes 5 and 10.
- The Bitstamp settlement proxy matched Kalshi's official result in 97.8% of windows.

So the edge against the stand-in market below did not survive contact with the real one. The model's
information is already in Kalshi's prices. The monitor keeps scoring every new window, so this verdict
updates on its own.

Earlier results (stand-in market):

1. **The model has a real but small edge in *probability accuracy*.** It was tested on
   all of 2026 (Jan 1 to Dec 2, 31,973 windows), which was never used for development.
   The selected model (gradient-boosted trees on all features) beat the strongest
   baseline in **11 of 12 months**. Log loss improved by 0.0040 (95% CI 0.0032 to 0.0050).
   Directional accuracy at the window open was **54.0% vs 53.2%**.
2. **That edge is fading.** It was strongest in Jan to Aug 2026. From September on, the
   *hypothetical* profit after Kalshi fees was about zero ($−8, $+4, $−1 per month on
   1-contract trades), and the November accuracy gain was a fifth of January's.
3. **The profit numbers are against a stand-in market, not Kalshi's real order book.**
   No historical Kalshi prices were available. A profit against the stand-in is
   necessary for a real edge, but not sufficient. Kalshi traders see the official index
   and order flow, and may already price everything this model knows.
4. **Fixed take-profit targets (sell at 70/75/80¢) lose money.** They raise the win rate
   but cut profit (details below). Holding to settlement, or selling only when the bid
   beats the model's own value, did best.
5. **Recommendation:** run the paper trader against live Kalshi quotes for several weeks
   before drawing any conclusion. Do not trade real money on these results.

## What the market actually settles on

Kalshi resolves a window YES if the **60-second average of the CF Benchmarks BRTI index
before the window closes is at least the 60-second average before it opened**. Values
are rounded to the cent, ties resolve YES, and missing index data resolves NO. The
target price is the previous window's final average.

We do not have historical BRTI, so the label uses a proxy. One-minute Bitstamp bars
stand in for the index (Bitstamp is one of BRTI's constituent exchanges):
`strike = OHLC4(bar T−1)` and `final = OHLC4(bar T+14)`. See `btc15m/settlement.py`.
Fee model: taker fee `0.07 × P × (1−P)` per contract, rounded up to the cent (exact
fees are also tested). Resting orders pay no fee on this series, but fills are not
guaranteed, so taker fills are assumed throughout.

## Data

- **Historical:** 2,587,356 consecutive one-minute Bitstamp BTC/USD bars, 2022-01-01 to
  2026-12-02 18:35 UTC, from the public GitHub mirror `ff137/bitstamp-btcusd-minute-data`.
  Missing minutes in the mirror are flat zero-volume candles. These are flagged as
  `stale` (0.3% of 2026 minutes, 1–4% in earlier years). Windows whose strike or final
  bar is stale, or with more than 3 stale bars, are excluded (about 6%).
- **Live (on your machine):** public REST candles (Bitstamp by default to match training;
  Coinbase and Kraken also available) and Kalshi's public market endpoint for quotes,
  target prices and official results.
- **Order-book imbalance, liquidations and funding:** no free historical source was
  reachable, so the models do **not** use them. The paper trader can log them going
  forward (`--micro`: Coinbase book imbalance, OKX funding, open interest and
  liquidations) so they can be tested once months of history exist.

## Features (all causal; `btc15m/features.py`)

A row is a (window, decision minute k) pair with k ∈ {0, 5, 10}: at the open, 5 minutes
in, and 10 minutes in. It uses only bars that have completed by then.

| Group | Features |
|---|---|
| base | distance of price to strike in volatility units (`z`), its random-walk probability logit, bar-average distance, k |
| momentum | 1–1440-minute returns, EMA gap, previous one and four windows' moves, path inside the window so far |
| volatility | EWMA, realized and Parkinson volatility, short/long volatility ratio, hour of day, weekend |
| flow | relative volume, close-location-weighted volume flow, stale-bar share |
| levels | distance to 15/60/240/1440-minute support and resistance, position in range, number of level touches, single-bar **rejections** (pierce a level and close back inside), **breakouts** and **failed breakouts**, candle wicks and body, distance to $1,000 round numbers |

## Method

- **Development:** 2022 to 2025. **Walk-forward:** six 6-month test folds, 2023-01 to 2025-12.
  Each fold trains on a trailing window (6 months, 12 months or expanding) that ends
  **one day before** the test block (embargo). The test folds never overlap.
- **109 configurations, 0 failures:** 3 baselines, 45 logistic regressions, 46 gradient-boosted
  tree models (sklearn `HistGradientBoostingClassifier`, the same histogram algorithm
  as LightGBM) and 15 ensembles (mean, logit-mean, and walk-forward stacking). Variants
  cover 6 feature sets, regularization, monotone constraints, in-window calibration,
  per-minute models and training-window length.
- **Primary reference:** `baseline_cal2`, the random-walk probability recalibrated per
  minute and including the de-noised bar-average price. An improvement only counts if
  it beats this.
- **Selection:** lowest walk-forward log loss, then a **1-standard-error rule** toward
  the simplest model (day-block bootstrap). Selected: `hgb_all_h1_exp`.
- **Holdout:** all of 2026, evaluated **once** under a protocol written beforehand.
  The model was retrained at the start of each month on all data up to one day before.
  A lock file (`results/holdout/HOLDOUT_LOCK.json`) records the run.
- **Leakage tests:** perturbing future prices and volumes leaves every earlier feature
  unchanged; the live single-row path equals the batch path (and matched to 5×10⁻⁶ on
  real data); the walk-forward embargo is asserted.

## Results

### Development (walk-forward 2023–2025, 293,514 out-of-sample rows)

| | log loss | vs baseline_cal2 (95% CI) | folds won |
|---|---|---|---|
| baseline_rw (raw random walk) | 0.55386 | +0.00059 | 0/6 |
| baseline_cal2 (reference) | 0.55327 | — | — |
| best logistic (`lr_levels_C1.0`) | 0.55002 | −0.00324 (−0.00377, −0.00274) | 6/6 |
| best ensemble (`ens_stack_all`) | 0.54956 | −0.00371 (−0.00423, −0.00324) | 6/6 |
| **selected `hgb_all_h1_exp`** | **0.54933** | **−0.00394 (−0.00450, −0.00342)** | **6/6** |

- 99 of 109 configurations beat the reference with a CI entirely below zero. The win
  is broad, not one lucky configuration.
- Best by feature set: all 0.54933, levels 0.54980, momentum 0.54981, volatility 0.55086,
  flow 0.55144, base 0.55170. **Support/resistance/rejection features and momentum each
  carry most of the gain.** Volume flow adds little.
- Where the signal comes from: at the window open it is mostly **short-term mean
  reversion**. The prior 30–240 minutes' move predicts the next window *against* the
  move (correlation about −0.05). That correlation weakened from −0.057 (2022) to −0.028
  (2025), an early sign of the decay seen in 2026.

### Holdout (2026-01-01 to 2026-12-02, 95,919 rows, monthly retraining)

| | log loss | Brier | accuracy | ECE | acc at k=0 / 5 / 10 |
|---|---|---|---|---|---|
| baseline_cal2 | 0.54647 | 0.18702 | 68.90% | 0.013 | 53.2 / 70.8 / 82.7% |
| **hgb_all_h1_exp** | **0.54244** | **0.18601** | **69.17%** | **0.010** | **54.0 / 70.7 / 82.8%** |

Improvement −0.00403 (95% CI −0.00501, −0.00315), better in 11 of 12 months. A model
trained once at the start of 2026 and never retrained did almost as well (−0.00388).

**Hypothetical PnL** (1 contract per window, buy at the stand-in ask, Kalshi taker fee
rounded up, 0.5¢ half-spread):

| entry threshold | trades | per trade | total (95% CI) |
|---|---|---|---|
| any positive edge | 20,984 | +1.69¢ | +$355 (+$224, +$477) |
| edge > 2¢ | 7,735 | +3.10¢ | +$240 (+$165, +$318) |

With a 1¢ half-spread: +$308 and +$184. **Month by month** (`results/holdout/monthly_breakdown.csv`):
Jan +$90, Feb +$41, Mar +$69, Apr +$26, May +$35, Jun +$21, Jul +$33, Aug +$44,
**Sep −$8, Oct +$4, Nov −$1**.

Caution on these dollars: against a *weaker* stand-in market (the raw random walk), even
the 2-parameter calibrated baseline "earns" +$236. Hypothetical profit depends heavily on
what the market is assumed to know.

### Entry and exit rules (`results/exits/`)

Entry: buy UP (YES) or DOWN (NO) at the first decision minute where the model's
probability beats the ask by more than the fee. Exit rules were chosen on Jul–Dec 2025
and confirmed on 2026 (any-edge entries):

| exit rule | 2025 H2 (selection) | 2026 (confirmation) | 2026 win rate |
|---|---|---|---|
| hold to settlement | +$201 | +$355 | 54.9% |
| sell at 70¢ | −$390 | −$446 | 58.2% |
| sell at 75¢ | −$312 | −$337 | 58.1% |
| sell at 80¢ | −$194 | −$154 | 58.2% |
| sell at 85¢ | −$87 | +$23 | 57.9% |
| sell at 90¢ | −$1 | +$130 | 57.1% |
| stop-loss at 30¢ | +$40 | −$202 | 44.9% |
| any take-profit + 30¢ stop | all negative | all negative | — |
| **model exit (chosen)** | **+$216** | **+$358** | 54.9% |

Take-profit targets *feel* better (more winning trades) but lose money. Each one gives
up the full $1 payout on contracts that would have won, and pays a second fee and
spread. When the market's price is a fair probability, a fixed target changes the
spread of outcomes, not the average. The chosen rule sells only when the bid, after the
fee, is worth more than the model thinks the contract is worth. That happened on about
4% of trades.

### Paper-trader replay on real data

A model trained only through 2026-11-28 was replayed minute by minute on 2026-11-29 to
2026-12-02, through the exact live code path. See `results/paper_replay/` and the
numbers in `RESULTS_REPLAY.md`. This is an operational test: 3.8 days is far too short
to measure an edge.

## Failed or negative experiments (kept on purpose)

- **Ensembles did not help:** no mean, logit-mean or stacked ensemble beat the best
  single model.
- **Recent-only training is worse:** 6-month windows lost about 30% of the gain
  (gradient-boosted trees −0.00277 vs −0.00394 expanding).
- **Calibration wrappers and monotone constraints** did not beat the plain model.
- **The de-noised baseline was no better than the plain calibrated baseline**
  (0.55327 vs 0.55323). It is still the reference, as declared before testing.
- **Fixed take-profits and stop-losses all reduced profit** (above).
- **XGBoost and LightGBM were *not* run.** The build environment had no package
  network access, so they could not be installed. The grid adds them automatically when
  `pip install -r requirements-optional.txt` succeeds. The sklearn histogram GBDT used
  here is the same algorithm family as LightGBM.
- **v7's experiment runner crashed** on current pandas (see `AUDIT_v7.md`).
- **Two bugs were found by tests and fixed during the build:** the strike was stored in
  float32 (15 of 487k labels changed), and the live path dropped the minute-0 decision.
  The live model-exit check also used a stale probability; the replay caught it.

## Limitations

- **Proxy label.** Bitstamp OHLC4 is not BRTI. Near-tie windows can resolve differently.
  Live, the paper trader uses Kalshi's actual target price and official result.
- **No historical Kalshi prices.** All profit figures use a stand-in market. The
  real book may be tighter, or already price the mean reversion.
- **Fills** are assumed at the quoted ask or bid, one contract at a time. Size and
  queue position are not modeled.
- **Regime decay.** The edge shrank through 2025 and late 2026. Weekly retraining and
  the kill switch (stop paper-entering when recent unseen performance is worse than
  baseline) are there for that.
- **Only three decision minutes** (0, 5, 10) were modeled. Exit checks use the
  stand-in price every minute.
- Results were produced in Python 3.13, scikit-learn 1.9.1 and pandas 3.0.5.

## Usage

```bash
pip install -r requirements.txt            # optional: -r requirements-optional.txt
python -m pytest -q                        # 20 tests (node needed for the browser-parity test)

# 1. data (git + github.com)
python scripts/fetch_data.py --source github --since 2022-01-01 --out data/btcusd_1m.csv.gz

# 2. research (about 25 min on 2 CPU cores), then the one-time holdout and the exit study
python scripts/run_experiments.py --csv data/btcusd_1m.csv.gz --rows data/rows.pkl --out results/dev
python scripts/run_holdout.py --rows data/rows.pkl --dev results/dev --out results/holdout
python scripts/run_exit_study.py --csv data/btcusd_1m.csv.gz --paths data/rows_allk.pkl \
    --dev results/dev --holdout results/holdout --out results/exits
python scripts/monthly_breakdown.py --holdout results/holdout

# 3. train through today
python scripts/train_model.py --csv data/btcusd_1m.csv.gz --config hgb_all_h1_exp --out models/champion.joblib

# 4. live paper testing (your machine; Ctrl-C to stop). Prints ENTER / SELL signals.
python scripts/paper_trade.py --artifact models/champion.joblib --source bitstamp --kalshi \
    --ledger paper/ --retrain-csv github:data/mirror           # add --micro to log order-book data
python scripts/paper_trade.py --summarize paper/
```

`models/champion.joblib` (trained through 2026-12-01) and `models/backfill_2026-11.joblib` (through 2026-10-31) are included. Load only joblib files
you created yourself.

Paper ledger files: `predictions.csv` (every decision), `signals.csv` (ENTER/SELL),
`settlements.csv` (official outcome and paper P&L), `retrain.csv`, `microstructure.csv`, `errors.csv`.

## Website (live terminal)

**https://jnmachado0502-maker.github.io/Genesis-V1/**: a dark/light trading terminal served by GitHub Pages from `docs/`.

- **Every second:** live BTC trades over the Bitstamp websocket (Coinbase fallback), a candlestick chart with
  crosshair, zoom and pan, the current window's target price, countdown, distance, and a live fair UP/DOWN chance.
- **Chart overlays (toggleable):** smooth 20-bar trend curve with a smoothed slope panel ($/min, green up / red down);
  1-hour and 4-hour ceilings and floors (highest high / lowest low of prior bars); rejection markers (price pokes
  through a ceiling or floor and closes back inside); FB = failed breakout. A second chart tracks the chance of UP
  through the current window: live line, Kalshi price, and the model's checks.
- **Your own lines:** ＋ Line (horizontal price level) and ＋ Trend (two clicks). Drag to move or offset, drag an end
  to re-angle, select + Delete to remove. Saved in your browser, with an on-screen alert when price crosses a line.
- **1s / 1m / 5m / 15m candles.** 1-second candles are built from the live trade stream since the page was opened.
- **Market read (rise or drop?):** trend over 15 min and 1 h, the 1-hour ceiling and floor with distances, the likely
  price range at the window close, and each active pattern (ceiling/floor rejections, breakouts, failed breakouts,
  strong climbs/drops, fast market) with what BTC did in the next 15 minutes after that pattern in 2022–2025
  (`docs/patterns.json`, from `scripts/pattern_stats.py`). Finding: patterns shift the odds of "higher in 15 min" by
  only 2–6 points (e.g. 45.7% after a strong 1-hour climb vs 50.2% usual), raise the chance of a big move in *both*
  directions, and leave the average move near zero. So they flag volatility more than direction; the ENTER box
  weighs them against Kalshi's price.
- **Cash-out monitor (every second):** while you hold UP or DOWN (the model's paper trade, or your own Kalshi
  trade entered with "I bought UP/DOWN at __¢"), it shows the chance your side still wins, what selling now returns,
  and one instruction: **Hold**, **Cash out now** (the bid after fees is worth more than your chance of $1),
  **No longer favored** (both options with their payoffs), or **Very likely winning** (option to lock it in).
  Alerts pop up, vibrate on phones, and flash the tab title when the favorite flips or a cash-out signal fires.
- **Model checks log:** every check (minute 0, 5, 10) with the call (BUY / NO EDGE / read only), the result once
  the window settles, and whether the model's lean was right.
- **Minutes 0, 5, 8 and 10:** the actual trained model runs **in the browser** (`docs/engine.js` + `docs/model.json`)
  and says what to do in plain words: "BUY UP / BUY DOWN / NO EDGE", the most you should pay for each side,
  and the bid at which selling early beats holding. `tests/test_engine_js.py` checks that the browser gives the
  same features and probabilities as Python. On 60 real windows the largest difference was 1×10⁻¹⁶.
- **Kalshi quotes** are read directly when Kalshi allows browser requests; otherwise the page says so and shows
  "pay up to" prices to compare with the Kalshi app.
- **News & sentiment:** recent BTC headlines (CryptoCompare, GDELT or Google News, whichever responds) scored bullish/bearish with a transparent word list,
  plus the Crypto Fear & Greed Index and a fast-market alert on volatility spikes. **Context only.** No
  historical news data was available to test whether it helps 15-minute calls, so it never changes the signal.
  The monitor logs it every 15 minutes (`monitor/news_log.csv`) so it can be tested later.
- Session signals are tracked and settled in your browser. Charts are plain SVG with no external libraries.

### Minute-8 check (added 2026-12-03)
The model now also checks at minute 8 of each window, and entries are allowed at 5, 8 or 10. Tested on 2026
(a second look at the holdout, trained through 2025): minute-8 accuracy 78.2% vs 78.0% for the baseline, log-loss
gain 4.5×10⁻³ (95% CI 3.2–5.9). Minutes 0/5/10 were unchanged (gains 2.2 / 4.5 / 5.3 ×10⁻³). The real-price monitor
scores minute 8 against Kalshi from now on.

## Monitoring and self-improvement (GitHub Actions)

| Workflow | When | What |
|---|---|---|
| `monitor.yml` | every 15 min (each run starts the next; commit `monitor/STOP` to pause) | Scores each settled window with an out-of-sample model against **Kalshi's real bid/ask** (public 1-minute candlesticks) and the **official result**. Logs paper trades with real fees and model exits, plus news mood. Writes `monitor/ledger.csv` and `docs/live.json`. The first run backfills from 2026-11-02 using `models/backfill_2026-11.joblib` (trained through Oct 31). |
| `retrain.yml` | Mondays | Champion/challenger refit on the newest data. Promotes only if not worse on unseen recent windows, then fits a **live confidence correction** from the monitor ledger (`btc15m/livecal.py`). The correction is adopted only if it improves *newer* windows it never saw. Re-exports `docs/model.json`. |
| `tests.yml` | every push | 20 tests, with the pinned versions in `requirements-lock.txt` (the model pickles need the same scikit-learn). |

Kill switch: if the model is worse than the baseline on recent unseen windows, it stops issuing paper signals.

### Follow-up experiment (after the holdout): recency weighting, rejected
Exponentially down-weighting old training rows (half-life 90/180/365 days), on the same 2023–2025 walk-forward:
365 days tied the current model (gain 3.94 vs 3.94 ×10⁻³ log loss), and 180 and 90 days were worse (3.85, 3.33).
The model is unchanged. See `results/dev/followup_recency_weighting.csv`.

## Layout

```
btc15m/      settlement, data, features, models, validation, backtest, exits, livecal,
             pipeline, live (Kalshi public + microstructure), paper, retrain
scripts/     fetch_data, run_experiments, run_holdout, run_exit_study,
             monthly_breakdown, train_model, paper_trade, build_site,
             publish_site.sh, export_model_js, monitor, weekly_retrain
tests/       settlement & fees, causality, walk-forward, exits, Kalshi parsing,
             paper replay, no-order-code guard
results/     dev/ holdout/ exits/ paper_replay/   (generated; see above)
docs/        live terminal: index.html, terminal.js, engine.js (model in JS), candles.js, charts.js,
             app.js, model.json, data.json, live.json (written by the monitor)
monitor/     ledger.csv, news_log.csv, retrain_log.jsonl (written by GitHub Actions)
AUDIT_v7.md  what was wrong with v7 and how it was fixed
```
