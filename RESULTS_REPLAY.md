# Paper-trader replay on real data (operational test)

- Model: `hgb_all_h1_exp`, trained only on data through 2026-11-28 (1-day embargo).
- Replay: real Bitstamp minutes 2026-11-29 00:00 to 2026-12-02 18:30 UTC, fed one minute
  at a time through the **same code path the live trader uses** (`PaperTrader.step`).
  Quotes come from the stand-in market (baseline_cal2 ± 0.5¢), because Kalshi's API is
  not reachable from the build environment. Entry edge > 2¢, model-exit rule.
- Consistency check: replay probabilities matched the batch research pipeline to within
  5×10⁻⁶ on all 1,086 matched decisions.

| | predictions | log loss | accuracy |
|---|---|---|---|
| model | 1,083 | 0.5681 | 65.9% |
| baseline_cal2 | 1,083 | 0.5652 | 66.6% |

Paper trades: 75 (72 held to settlement, 3 model exits), hypothetical P&L **+$2.92**
(+3.9¢ per contract).

Over these 3.8 days the model's probabilities were slightly *worse* than the baseline,
while the paper P&L was slightly positive. Both are noise at this sample size (the
2026 holdout needed months to show a significant difference). The point of this run
is that the pipeline works end to end on real data: data, features, prediction, entry,
exit and settlement. It is not evidence for or against an edge.
