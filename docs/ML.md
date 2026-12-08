# Machine Learning Engine and Evaluation Protocol (Phase 5)

This document was written before the models were evaluated on real data. The test block is used once. If a result disappoints, it is reported as it is, and the method is not changed afterwards.

## Question

Do the `sol_ta` features predict 6-hour SOL/USDT moves well enough to trade profitably after fees and slippage, out of sample?

A good accuracy score does not answer this question. A model can be right more often than chance and still lose money on every trade.

## Labels (`app/ml/labels.py`, `app/ml/costs.py`)

- **Decision:** made at the close of candle *t*. The features use only data available at that close.
- **Trade:** enter at the next candle's open, exit at the close of candle *t + 6*.
- **Costs** (`CostModel`), charged on both legs:
  - fee: 0.10% per side (Binance spot taker)
  - adverse slippage: 0.05% per side
  - total: about 0.30% round trip
- **Labels:**
  - `BUY (1)` if the net long return is above `min_edge` (0)
  - `SELL (-1)` if the net short return is above `min_edge`
  - `HOLD (0)` otherwise, meaning costs would consume the move
- **Undefined labels:** a label is undefined if its 6-bar horizon runs past the data or crosses a missing candle.
- **Shared costs:** labels and the trading evaluation use the same cost functions.

## Data and splits (`app/ml/dataset.py`, `app/ml/splits.py`)

- **Rows:** only rows with all 47 features valid and a defined label. Nothing is filled in.
- **Order:** rows stay in time order and are never shuffled.
- **Split:** train 60%, validation 20%, test 20%, cut by row count.
- **Time-based purging:** a row is kept for an earlier block only if its label window ends strictly before the next block begins.
  - Train rows are purged before validation.
  - All development rows (train and validation) are purged before test.
- **Development:** train plus validation, used for the final refit.
- **Purged CV:** 5 forward-chaining folds inside development, so training data always comes before the evaluated fold. No embargo is needed because no training row comes after its test fold.
- **Walk-forward:** an expanding window, 365 days of initial training, retrained every 30 days with the chosen settings.

## Models (`app/ml/models.py`)

| Model | Grid (validation only) |
|---|---|
| Logistic Regression (standardized) | C ∈ {0.01, 0.1, 1}, class_weight ∈ {none, balanced} |
| Random Forest (300 trees, sqrt features) | max_depth ∈ {6, 12}, min_samples_leaf ∈ {50, 200}, class_weight ∈ {none, balanced_subsample} |
| XGBoost (hist, 300 rounds, subsample 0.8, colsample 0.8) | max_depth ∈ {3, 5}, learning_rate ∈ {0.03, 0.1}, class_weight ∈ {none, balanced} |
| Always-HOLD | never trades (required baseline) |
| Majority class | the most frequent training class, at its training prior |
| Buy & hold | benchmark over the same span |

- **Class imbalance:** handled only through the `class_weight` hyperparameter. Weights are computed from the training labels, and no resampling is used. The report shows the effect of turning weighting on and off.
- **Reproducibility:** `random_state = 42` is used throughout.

## Pre-registered procedure (`app/ml/experiment.py`)

1. **Hyperparameters:** fit on train and keep the setting with the best balanced accuracy on validation. Ties go to the earlier grid entry.
2. **Confidence threshold:** from {0.40, 0.45, …, 0.70}, choose the one with the highest net return on validation among thresholds that produce at least 30 trades.
3. **Purged CV:** run on development with those settings and that threshold.
4. **Eligibility:** a model is eligible only if all of these hold:
   - validation net return > 0
   - CV mean net return > 0
   - at least 3 of the 5 CV folds are profitable

   The eligible model with the highest CV mean is selected. If no model is eligible, the verdict is "no proven edge" and always-HOLD is preferred.
5. **Final test:** refit every model on development and evaluate it once on test. Report classification metrics, trading metrics, the baselines, and a bootstrap 95% CI for expectancy per trade.
6. **Walk-forward results:** reported for the whole span and separately for the test period. Windows before the validation block used hyperparameters chosen later, so only the test-period windows are fully clean.

## Trading evaluation (`app/ml/trading.py`)

These are not the Phase 8 backtester. They exist to judge the ML signal.

- **When a trade opens:** only if the predicted class is BUY or SELL and its probability is at least the threshold. Predictions that don't meet this produce no trade.
- **Positions:** one at a time, with no overlapping trades. Each trade exits at the horizon, with no stops.
- **Sizing:** position = 1.0 × equity, with no leverage and compounding.
- **Marking:** equity is marked to market at every close at liquidation value, so drawdowns include losses on open trades.
- **Metrics:**
  - net return, max drawdown
  - Sharpe and Sortino, from daily returns × √365
  - win rate, expectancy, profit factor, exposure
  - long and short results separately
  - bootstrap CI and t-statistic for expectancy

## Registry (`app/ml/registry.py`)

Each model is stored as `models/registry/<algorithm>-v<N>-<UTC>/model.joblib`. That file is git-ignored and protected by a hash check. Next to it, `metadata.json` (committed) records:

- algorithm, version, hyperparameters, threshold
- feature schema id and hash, label config and id
- training, validation and test ranges, and the dataset fingerprint
- validation, CV and test metrics
- model file SHA-256, dependency versions, and a code fingerprint

When a model is loaded, its file hash and schema id are checked. Every model is registered with status `candidate`. Nothing is deployed, and `ai/sol_model.joblib` is not touched.

## Interpretation rules

- **Importance is descriptive, not causal.** Feature importance comes from three sources: random forest impurity, XGBoost gain, and permutation importance on validation.
- **A significant edge needs** a bootstrap CI for test expectancy that excludes zero, plus consistent walk-forward results.
- **Otherwise the result is "no proven edge"**, even if one test number is positive.

## Run

```bash
docker compose run --rm dev python -m app.ml run     # ~10 min; writes docs/reports/phase5_ml_*.{md,json}
```
