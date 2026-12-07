"""Phase 5 experiment: the pre-registered model development procedure.

The procedure is fixed in code (and docs/ML.md) BEFORE the test block is
evaluated. The test block is touched exactly once, at the end, and nothing
computed from it feeds back into any choice.

    1. Chronological split: train 60% | validation 20% | test 20% (purged).
    2. Hyper-parameters per algorithm: fit on TRAIN, pick the best validation
       balanced accuracy (ties -> earlier grid entry).
    3. Confidence threshold: on VALIDATION, the threshold with the highest
       net total return among those producing >= min_val_trades trades.
    4. Robustness: purged forward-chaining CV (5 folds) inside DEVELOPMENT
       (train + validation) with the chosen hyper-parameters and threshold.
    5. Eligibility: validation net return > 0 AND CV mean net return > 0 AND
       >= 3 of 5 CV folds profitable. Among eligible models the highest CV
       mean net return is "selected"; if none is eligible, no model is
       selected and the always-HOLD baseline (no trading) stands.
    6. Final test: every model is refit on DEVELOPMENT (purged before test)
       and evaluated once on TEST, with its chosen threshold, next to the
       always-HOLD, majority-class and buy-and-hold baselines.
    7. Walk-forward: expanding window, retrain every ``wf_step_days`` with the
       chosen hyper-parameters, predict the next block; reported for the
       whole span and separately for the test period.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd
from sklearn.inspection import permutation_importance

from app.core.logging import get_logger
from app.data.timeframes import timeframe_to_ms
from app.ml.dataset import MLDataset, label_distribution
from app.ml.labels import CLASSES
from app.ml.metrics import classification_metrics
from app.ml.models import PARAM_GRIDS, RANDOM_STATE, TRAINED_ALGORITHMS, make_model, proba_in_class_order
from app.ml.registry import ModelRegistry
from app.ml.splits import forward_folds, three_way_split
from app.ml.trading import TradingConfig, buy_and_hold, period_returns, simulate_trades

log = get_logger(__name__)
DAY_MS = 86_400_000

SELECTION_RULE = (
    "Eligible if validation net return > 0 (with >= min_val_trades trades) AND purged-CV mean net "
    "return > 0 AND >= cv_min_positive_folds of the CV folds are profitable. The eligible model with "
    "the highest CV mean net return is selected; if none is eligible, no model is selected and the "
    "always-HOLD baseline (no trading) is preferred. The test block plays no part in this choice."
)


@dataclass
class ExperimentConfig:
    fractions: tuple = (0.6, 0.2, 0.2)
    thresholds: tuple = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
    min_val_trades: int = 30
    cv_folds: int = 5
    cv_min_positive_folds: int = 3
    wf_initial_days: int = 365
    wf_step_days: int = 30
    position_fraction: float = 1.0
    permutation_repeats: int = 5
    algorithms: tuple = TRAINED_ALGORITHMS
    grids: dict = field(default_factory=lambda: PARAM_GRIDS)
    seed: int = RANDOM_STATE

    def to_dict(self) -> dict:
        d = asdict(self)
        d["grids"] = {k: v for k, v in self.grids.items() if k in self.algorithms}
        return d


def _ts(ms) -> str:
    return str(pd.Timestamp(int(ms), unit="ms", tz="UTC"))


def _range(ds: MLDataset, idx: np.ndarray) -> dict:
    if len(idx) == 0:
        return {"rows": 0}
    return {"rows": int(len(idx)), "first": _ts(ds.timestamps[idx[0]]), "last": _ts(ds.timestamps[idx[-1]]),
            "label_distribution": label_distribution(ds.y[idx])}


class Experiment:
    def __init__(self, ds: MLDataset, cfg: ExperimentConfig | None = None) -> None:
        self.ds = ds
        self.cfg = cfg or ExperimentConfig()
        lc = ds.label_config
        self.base_trading = TradingConfig(horizon_bars=lc.horizon_bars, timeframe=lc.timeframe,
                                          position_fraction=self.cfg.position_fraction, costs=lc.costs)

    # ----------------------------------------------------------- helpers
    def _fit(self, algorithm: str, params: dict, idx: np.ndarray):
        model = make_model(algorithm, params)
        model.fit(self.ds.X.iloc[idx], self.ds.y[idx])
        return model

    def _proba(self, model, idx: np.ndarray) -> np.ndarray:
        return proba_in_class_order(model, self.ds.X.iloc[idx])

    def _trade(self, idx: np.ndarray, proba: np.ndarray, threshold: float) -> dict:
        cfg = TradingConfig(**{**self.base_trading.to_dict(), "confidence_threshold": threshold,
                               "costs": self.base_trading.costs})
        return simulate_trades(self.ds.timestamps[idx], proba, self.ds.candles, cfg)

    def _evaluate(self, idx, proba, threshold) -> dict:
        y_pred = np.array(CLASSES)[np.argmax(proba, axis=1)]
        sim = self._trade(idx, proba, threshold)
        return {"classification": classification_metrics(self.ds.y[idx], y_pred, proba),
                "trading": sim["metrics"], "_sim": sim}

    def _bh(self, idx: np.ndarray) -> dict:
        return buy_and_hold(self.ds.candles, int(self.ds.timestamps[idx[0]]),
                            int(self.ds.timestamps[idx[-1]])
                            + self.ds.label_config.horizon_bars * timeframe_to_ms(self.ds.label_config.timeframe),
                            self.ds.label_config.costs)

    # --------------------------------------------------------------- run
    def run(self, registry: ModelRegistry | None = None) -> dict:
        t_start = time.perf_counter()
        ds, cfg = self.ds, self.cfg
        split = three_way_split(ds.timestamps, ds.label_end_ms, cfg.fractions)
        tr, va, dev, te = split["train"], split["validation"], split["development"], split["test"]

        results: dict = {
            "config": cfg.to_dict(),
            "dataset": {**ds.info, "fingerprint": ds.fingerprint, "feature_schema_id": ds.schema.id,
                        "label_config": ds.label_config.to_dict(), "label_config_id": ds.label_config.id},
            "splits": {"train": _range(ds, tr), "validation": _range(ds, va), "development": _range(ds, dev),
                       "test": _range(ds, te), "purged_train": split["purged_train"],
                       "purged_validation": split["purged_validation"],
                       "purged_development": split["purged_development"]},
            "models": {},
        }

        # ---- baselines (validation: fit on train; test: fit on development)
        base = {}
        for name in ("always_hold", "majority"):
            m_val = self._fit(name, {}, tr)
            m_test = self._fit(name, {}, dev)
            base[name] = {
                "validation": self._strip(self._evaluate(va, self._proba(m_val, va), 0.0)),
                "test": self._strip(self._evaluate(te, self._proba(m_test, te), 0.0)),
            }
        base["buy_and_hold"] = {"validation": self._bh(va), "test": self._bh(te)}
        results["baselines"] = base

        cv_folds = forward_folds(ds.timestamps, ds.label_end_ms, candidate=dev, n_folds=cfg.cv_folds)
        results["cv_folds"] = [f.describe(ds.timestamps) for f in cv_folds]

        for algorithm in cfg.algorithms:
            log.info("ml.algorithm", extra={"algorithm": algorithm})
            results["models"][algorithm] = self._develop(algorithm, tr, va, dev, te, cv_folds, registry)

        # ---- pre-registered selection
        eligible = {a: r for a, r in results["models"].items() if r["selection"]["eligible"]}
        selected = max(eligible, key=lambda a: eligible[a]["cv"]["mean_net_return"]) if eligible else None
        results["selection"] = {
            "rule": SELECTION_RULE,
            "eligible": sorted(eligible),
            "selected": selected,
            "verdict": (f"{selected} passed the validation/CV criteria; see test results for out-of-sample evidence."
                        if selected else
                        "No model passed the pre-registered validation/CV criteria: no proven edge. "
                        "The always-HOLD baseline (no trading) is preferred."),
        }

        results["walk_forward"] = self._walk_forward(results, va, te)
        results["runtime_seconds"] = round(time.perf_counter() - t_start, 1)
        return results

    @staticmethod
    def _periods(equity: pd.Series, close: pd.Series, val_start, test_start) -> list[dict]:
        """Walk-forward equity growth before / during the validation block and in the test block."""
        first, last = equity.index[0], equity.index[-1]
        bounds = [first, max(first, val_start), max(first, test_start), last]
        names = ("before_validation", "validation_period", "test_period")
        eq, bh = period_returns(equity, bounds), period_returns(close, bounds)
        return [{"period": n, "start": str(bounds[i]), "end": str(bounds[i + 1]), "net_return": eq[i],
                 "buy_and_hold_close_to_close": bh[i]} for i, n in enumerate(names)]

    @staticmethod
    def _strip(ev: dict) -> dict:
        return {k: v for k, v in ev.items() if not k.startswith("_")}

    def _develop(self, algorithm, tr, va, dev, te, cv_folds, registry) -> dict:
        ds, cfg = self.ds, self.cfg
        grid = cfg.grids[algorithm]

        # 2. hyper-parameters on validation
        grid_results = []
        fitted = {}
        for i, params in enumerate(grid):
            model = self._fit(algorithm, params, tr)
            proba = self._proba(model, va)
            y_pred = np.array(CLASSES)[np.argmax(proba, axis=1)]
            m = classification_metrics(ds.y[va], y_pred, proba)
            grid_results.append({"params": params, "balanced_accuracy": m["balanced_accuracy"],
                                 "accuracy": m["accuracy"], "macro_f1": m["macro_f1"], "log_loss": m["log_loss"],
                                 "prediction_distribution": m["prediction_distribution"]})
            fitted[i] = (model, proba)
        best_i = max(range(len(grid)), key=lambda i: (grid_results[i]["balanced_accuracy"] or 0, -i))
        best_params = grid[best_i]
        best_model, best_val_proba = fitted[best_i]

        # class-weight impact: best entry with the other class_weight, same other params
        cw_impact = None
        if "class_weight" in best_params:
            for j, params in enumerate(grid):
                if j != best_i and {k: v for k, v in params.items() if k != "class_weight"} == \
                        {k: v for k, v in best_params.items() if k != "class_weight"}:
                    cw_impact = {"chosen": best_params["class_weight"], "alternative": params["class_weight"],
                                 "chosen_val": {k: grid_results[best_i][k] for k in ("balanced_accuracy", "accuracy", "log_loss")},
                                 "alternative_val": {k: grid_results[j][k] for k in ("balanced_accuracy", "accuracy", "log_loss")},
                                 "alternative_prediction_distribution": grid_results[j]["prediction_distribution"],
                                 "chosen_prediction_distribution": grid_results[best_i]["prediction_distribution"]}

        # 3. confidence threshold on validation
        sweep = []
        for th in cfg.thresholds:
            m = self._trade(va, best_val_proba, th)["metrics"]
            sweep.append({"threshold": th, "trades": m["trades"], "total_return": m["total_return"],
                          "expectancy": m["expectancy"], "win_rate": m["win_rate"], "max_drawdown": m["max_drawdown"]})
        qualifying = [s for s in sweep if s["trades"] >= cfg.min_val_trades]
        if qualifying:
            chosen = max(qualifying, key=lambda s: (s["total_return"], -s["threshold"]))
            threshold, th_note = chosen["threshold"], "max validation net return with enough trades"
        else:
            threshold, th_note = max(cfg.thresholds), f"no threshold produced >= {cfg.min_val_trades} validation trades"
        val_eval = self._evaluate(va, best_val_proba, threshold)

        # 4. purged CV inside development
        fold_rows = []
        for f in cv_folds:
            m = self._fit(algorithm, best_params, f.train)
            ev = self._evaluate(f.test, self._proba(m, f.test), threshold)
            fold_rows.append({**f.describe(ds.timestamps),
                              "balanced_accuracy": ev["classification"]["balanced_accuracy"],
                              "net_return": ev["trading"]["total_return"], "trades": ev["trading"]["trades"],
                              "expectancy": ev["trading"]["expectancy"],
                              "buy_and_hold": self._bh(f.test)["total_return"]})
        rets = [r["net_return"] for r in fold_rows]
        cv = {"folds": fold_rows,
              "mean_net_return": round(float(np.mean(rets)), 6) if rets else None,
              "positive_folds": int(sum(r > 0 for r in rets)),
              "mean_balanced_accuracy": round(float(np.mean([r["balanced_accuracy"] for r in fold_rows])), 4) if fold_rows else None}

        # 5. eligibility
        val_ret = val_eval["trading"]["total_return"]
        eligible = bool(qualifying and val_ret > 0 and cv["mean_net_return"] is not None
                        and cv["mean_net_return"] > 0 and cv["positive_folds"] >= cfg.cv_min_positive_folds)

        # permutation importance on validation (train-fitted model)
        perm = permutation_importance(best_model, ds.X.iloc[va], ds.y[va], scoring="balanced_accuracy",
                                      n_repeats=cfg.permutation_repeats, random_state=cfg.seed, n_jobs=1)
        perm_rank = sorted(zip(ds.X.columns, perm.importances_mean, perm.importances_std),
                           key=lambda t: -t[1])

        # 6. final refit on development, single test evaluation
        final = self._fit(algorithm, best_params, dev)
        test_eval = self._evaluate(te, self._proba(final, te), threshold)
        native = self._native_importance(algorithm, final)

        out = {
            "grid": grid_results,
            "best_params": best_params,
            "class_weight_impact": cw_impact,
            "threshold_sweep_validation": sweep,
            "confidence_threshold": threshold,
            "threshold_note": th_note,
            "validation": self._strip(val_eval),
            "cv": cv,
            "selection": {"eligible": eligible, "validation_net_return": val_ret,
                          "cv_mean_net_return": cv["mean_net_return"], "cv_positive_folds": cv["positive_folds"]},
            "test": self._strip(test_eval),
            "importance": {
                "native": native,
                "permutation_validation_top": [{"feature": f, "mean": round(float(mu), 5), "std": round(float(sd), 5)}
                                               for f, mu, sd in perm_rank[:15]],
                "permutation_validation_all": {f: round(float(mu), 5) for f, mu, _ in perm_rank},
            },
            "_test_equity": test_eval["_sim"]["equity"],
        }

        if registry is not None:
            record = registry.register(final, {
                "algorithm": algorithm,
                "hyperparameters": best_params,
                "confidence_threshold": threshold,
                "label_config": ds.label_config.to_dict(),
                "label_config_id": ds.label_config.id,
                "training_range": _range(ds, dev),
                "validation_range": _range(ds, va),
                "test_range": _range(ds, te),
                "dataset_fingerprint": ds.fingerprint,
                "random_state": cfg.seed,
                "validation_metrics": {"classification": val_eval["classification"], "trading": val_eval["trading"]},
                "cv_metrics": cv,
                "out_of_sample_test_metrics": {"classification": test_eval["classification"], "trading": test_eval["trading"]},
                "selection": out["selection"],
                "notes": "Refit on development (train+validation) with validation-chosen hyper-parameters. "
                         "Candidate only: not connected to live or paper trading.",
            }, ds.schema)
            out["registry"] = {k: record[k] for k in ("model_id", "model_version", "status", "model_file_sha256")}
        return out

    @staticmethod
    def _native_importance(algorithm: str, model) -> list[dict] | None:
        names = None
        if algorithm == "random_forest":
            values, kind = model.feature_importances_, "impurity (mean decrease in Gini)"
        elif algorithm == "xgboost":
            values, kind = model.feature_importances_, "gain"
        elif algorithm == "logreg":
            coef = model[-1].coef_            # standardized inputs -> comparable magnitudes
            values, kind = np.abs(coef).mean(axis=0), "mean |coefficient| on standardized features"
        else:
            return None
        names = model.feature_names_in_ if hasattr(model, "feature_names_in_") else None
        if names is None and algorithm == "logreg":
            names = model[0].feature_names_in_
        if names is None:
            return None
        order = np.argsort(-np.asarray(values))
        return [{"feature": str(names[i]), "importance": round(float(values[i]), 5), "kind": kind}
                for i in order[:15]]

    def _walk_forward(self, results: dict, val_idx: np.ndarray, test_idx: np.ndarray) -> dict:
        ds, cfg = self.ds, self.cfg
        folds = forward_folds(ds.timestamps, ds.label_end_ms,
                              initial_train_ms=cfg.wf_initial_days * DAY_MS, step_ms=cfg.wf_step_days * DAY_MS)
        out = {"windows": len(folds), "initial_train_days": cfg.wf_initial_days, "step_days": cfg.wf_step_days,
               "note": ("Hyper-parameters and thresholds were chosen on the validation block. Windows before it "
                        "used settings chosen on later data; windows inside it overlap the period the threshold "
                        "was tuned on (optimistic). Only test-period windows are fully clean."),
               "models": {}}
        if not folds:
            return out
        test_start = ds.timestamps[test_idx[0]]
        to_dt = lambda ms: pd.Timestamp(int(ms), unit="ms", tz="UTC")  # noqa: E731
        c = ds.candles
        close = pd.Series(c["close"].to_numpy(), index=pd.to_datetime(c["timestamp"].to_numpy(), unit="ms", utc=True))
        for algorithm in cfg.algorithms:
            r = results["models"][algorithm]
            params, th = r["best_params"], r["confidence_threshold"]
            rows, probas, windows = [], [], []
            for f in folds:
                m = self._fit(algorithm, params, f.train)
                p = self._proba(m, f.test)
                ev = self._evaluate(f.test, p, th)
                windows.append({"window": f.name, "test_first": _ts(ds.timestamps[f.test[0]]),
                                "test_last": _ts(ds.timestamps[f.test[-1]]), "train_rows": int(len(f.train)),
                                "balanced_accuracy": ev["classification"]["balanced_accuracy"],
                                "net_return": ev["trading"]["total_return"], "trades": ev["trading"]["trades"],
                                "buy_and_hold": self._bh(f.test)["total_return"]})
                rows.append(f.test)
                probas.append(p)
            idx = np.concatenate(rows)
            proba = np.concatenate(probas)
            full = self._evaluate(idx, proba, th)
            in_test = ds.timestamps[idx] >= test_start
            test_part = self._evaluate(idx[in_test], proba[in_test], th) if in_test.any() else None
            dev_part = self._evaluate(idx[~in_test], proba[~in_test], th) if (~in_test).any() else None
            out["models"][algorithm] = {
                "windows": windows,
                "oos_span": _range(ds, idx),
                "all": self._strip(full),
                "development_period": self._strip(dev_part) if dev_part else None,
                "test_period": self._strip(test_part) if test_part else None,
                "profitable_windows": int(sum(w["net_return"] > 0 for w in windows)),
                "losing_windows": int(sum(w["net_return"] < 0 for w in windows)),
                "no_trade_windows": int(sum(w["trades"] == 0 for w in windows)),
                "periods": self._periods(full["_sim"]["equity"], close,
                                         to_dt(ds.timestamps[val_idx[0]]), to_dt(test_start)),
                "_equity": full["_sim"]["equity"],
            }
        out["buy_and_hold"] = {
            "all": self._bh(np.concatenate([f.test for f in folds])),
            "test_period": self._bh(test_idx),
        }
        return out
