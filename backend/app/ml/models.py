"""Candidate forecasting models (Seasonal Naive, ETS, Croston/TSB, LightGBM + SHAP) (Sec 6.1, FR-15)."""

from dataclasses import dataclass
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
import shap
from app.pipeline.features import FEATURE_COLUMNS, FEATURE_LABELS, build_features
from statsmodels.tsa.holtwinters import ExponentialSmoothing


@dataclass
class ForecastOutputs:
    """Predictions for future horizon rows (one row per series per horizon day)."""

    frame: pd.DataFrame  # store_id, item_id, dept_id, cat_id, state_id, target_date, point, q10, q50, q90, explanations


class SeasonalNaiveForecaster:
    """7-day Seasonal Naive baseline (Must, Sec 6.1)."""

    name = "seasonal_naive"

    def fit_predict(
        self,
        history_df: pd.DataFrame,
        future_df: pd.DataFrame,
    ) -> pd.DataFrame:
        hist = history_df.sort_values(["store_id", "item_id", "date"])
        fut = future_df.sort_values(["store_id", "item_id", "date"]).copy()

        rows = []
        for (store_id, item_id), f_grp in fut.groupby(["store_id", "item_id"], sort=False):
            h_grp = hist[(hist["store_id"] == store_id) & (hist["item_id"] == item_id)]
            tail = h_grp["units"].to_numpy(dtype=float)[-7:]
            if len(tail) == 0:
                tail = np.array([0.0])
            std_est = float(np.std(h_grp["units"].to_numpy(dtype=float)[-28:])) if len(h_grp) > 1 else 1.0
            for step_idx, r in enumerate(f_grp.itertuples(index=False)):
                pt = max(0.0, float(tail[step_idx % len(tail)]))
                # Uncalibrated empirical spread; conformal step refines this later
                spread = max(0.5, 1.2815 * std_est)
                rows.append(
                    {
                        "store_id": r.store_id,
                        "item_id": r.item_id,
                        "dept_id": r.dept_id,
                        "cat_id": r.cat_id,
                        "state_id": getattr(r, "state_id", r.store_id.split("_")[0]),
                        "target_date": pd.to_datetime(r.date).date(),
                        "point": pt,
                        "q10": max(0.0, pt - spread),
                        "q50": pt,
                        "q90": pt + spread,
                        "explanations": None,
                    }
                )
        return pd.DataFrame(rows)


class ETSForecaster:
    """ETS statistical forecaster with graceful fallback for short/constant series (Must, Sec 6.1)."""

    name = "ets"

    def fit_predict(
        self,
        history_df: pd.DataFrame,
        future_df: pd.DataFrame,
    ) -> pd.DataFrame:
        hist = history_df.sort_values(["store_id", "item_id", "date"])
        fut = future_df.sort_values(["store_id", "item_id", "date"]).copy()

        rows = []
        for (store_id, item_id), f_grp in fut.groupby(["store_id", "item_id"], sort=False):
            h_grp = hist[(hist["store_id"] == store_id) & (hist["item_id"] == item_id)]
            y = h_grp["units"].to_numpy(dtype=float)
            horizon = len(f_grp)
            preds: np.ndarray
            resid_std: float

            if len(y) >= 21 and np.std(y) > 1e-6:
                try:
                    model = ExponentialSmoothing(
                        y[-140:],
                        trend=None,
                        seasonal="add",
                        seasonal_periods=7,
                        initialization_method="estimated",
                    ).fit(optimized=True)
                    preds = np.maximum(0.0, np.asarray(model.forecast(horizon), dtype=float))
                    resid_std = float(np.std(model.resid)) if len(model.resid) > 2 else float(np.std(y[-28:]))
                except Exception:  # noqa: BLE001
                    mean_val = float(np.mean(y[-28:])) if len(y) > 0 else 0.0
                    preds = np.full(horizon, max(0.0, mean_val))
                    resid_std = float(np.std(y[-28:])) if len(y) > 1 else 1.0
            else:
                mean_val = float(np.mean(y[-28:])) if len(y) > 0 else 0.0
                preds = np.full(horizon, max(0.0, mean_val))
                resid_std = float(np.std(y[-28:])) if len(y) > 1 else 1.0

            for step_idx, r in enumerate(f_grp.itertuples(index=False)):
                pt = float(preds[step_idx])
                spread = max(0.3, 1.2815 * resid_std * np.sqrt(1.0 + step_idx / 28.0))
                rows.append(
                    {
                        "store_id": r.store_id,
                        "item_id": r.item_id,
                        "dept_id": r.dept_id,
                        "cat_id": r.cat_id,
                        "state_id": getattr(r, "state_id", r.store_id.split("_")[0]),
                        "target_date": pd.to_datetime(r.date).date(),
                        "point": pt,
                        "q10": max(0.0, pt - spread),
                        "q50": pt,
                        "q90": pt + spread,
                        "explanations": None,
                    }
                )
        return pd.DataFrame(rows)


class CrostonTSBForecaster:
    """Teunter-Syntetos-Babai (TSB) intermittent demand model (Should, Sec 6.1, FR-14)."""

    name = "croston_tsb"

    def __init__(self, alpha_d: float = 0.15, alpha_p: float = 0.15) -> None:
        self.alpha_d = alpha_d
        self.alpha_p = alpha_p

    def _tsb_forecast(self, y: np.ndarray) -> tuple[float, float]:
        if len(y) == 0 or np.all(y <= 0):
            return 0.0, 0.5
        nz = y[y > 0]
        z = float(nz[0])
        p = float(np.mean(y > 0))
        for val in y:
            if val > 0:
                p = p + self.alpha_p * (1.0 - p)
                z = z + self.alpha_d * (float(val) - z)
            else:
                p = p + self.alpha_p * (0.0 - p)
        rate = max(0.0, p * z)
        std_est = float(np.std(y[-28:])) if len(y) > 1 else max(0.5, rate)
        return rate, std_est

    def fit_predict(
        self,
        history_df: pd.DataFrame,
        future_df: pd.DataFrame,
    ) -> pd.DataFrame:
        hist = history_df.sort_values(["store_id", "item_id", "date"])
        fut = future_df.sort_values(["store_id", "item_id", "date"]).copy()
        rows = []
        for (store_id, item_id), f_grp in fut.groupby(["store_id", "item_id"], sort=False):
            h_grp = hist[(hist["store_id"] == store_id) & (hist["item_id"] == item_id)]
            rate, std_est = self._tsb_forecast(h_grp["units"].to_numpy(dtype=float))
            spread = max(0.2, 1.2815 * std_est)
            for r in f_grp.itertuples(index=False):
                rows.append(
                    {
                        "store_id": r.store_id,
                        "item_id": r.item_id,
                        "dept_id": r.dept_id,
                        "cat_id": r.cat_id,
                        "state_id": getattr(r, "state_id", r.store_id.split("_")[0]),
                        "target_date": pd.to_datetime(r.date).date(),
                        "point": rate,
                        "q10": max(0.0, rate - spread),
                        "q50": rate,
                        "q90": rate + spread,
                        "explanations": None,
                    }
                )
        return pd.DataFrame(rows)


class LightGBMForecaster:
    """Global LightGBM with Tweedie point objective + quantile models (0.1, 0.5, 0.9) and SHAP (FR-15)."""

    name = "lightgbm_tweedie"

    def __init__(self, random_seed: int = 42, n_estimators: int = 160) -> None:
        self.random_seed = random_seed
        self.n_estimators = n_estimators
        self.point_model: lgb.LGBMRegressor | None = None
        self.q_models: dict[float, lgb.LGBMRegressor] = {}
        self.explainer: shap.TreeExplainer | None = None

    def fit(self, history_df: pd.DataFrame) -> None:
        feat_df = build_features(history_df)
        # Drop early warm-up rows where lag_28 is unavailable so training sees clean lag context
        train_df = feat_df.dropna(subset=["lag_28"]).copy()
        if train_df.empty:
            train_df = feat_df.copy()

        X = train_df[FEATURE_COLUMNS]
        y = np.maximum(0.0, train_df["units"].to_numpy(dtype=float))

        common_params: dict[str, Any] = {
            "n_estimators": self.n_estimators,
            "learning_rate": 0.06,
            "num_leaves": 31,
            "min_child_samples": 15,
            "subsample": 0.85,
            "colsample_bytree": 0.85,
            "random_state": self.random_seed,
            "n_jobs": -1,
            "verbose": -1,
        }

        self.point_model = lgb.LGBMRegressor(
            objective="tweedie",
            tweedie_variance_power=1.2,
            **common_params,
        )
        self.point_model.fit(X, y)

        for q in (0.1, 0.5, 0.9):
            qm = lgb.LGBMRegressor(objective="quantile", alpha=q, **common_params)
            qm.fit(X, y)
            self.q_models[q] = qm

        self.explainer = shap.TreeExplainer(self.point_model)

    def _format_shap_drivers(self, shap_row: np.ndarray, feature_row: pd.Series) -> list[dict[str, Any]]:
        """Convert SHAP contributions into plain-language drivers before reconciliation (FR-15)."""
        order = np.argsort(np.abs(shap_row))[::-1][:5]
        drivers: list[dict[str, Any]] = []
        for idx in order:
            col = FEATURE_COLUMNS[int(idx)]
            val = float(shap_row[int(idx)])
            f_val = feature_row[col]
            feat_str = "missing" if pd.isna(f_val) else f"{float(f_val):.2f}"
            direction = "increases" if val >= 0 else "decreases"
            label = FEATURE_LABELS.get(col, col)
            drivers.append(
                {
                    "feature": col,
                    "label": label,
                    "feature_value": None if pd.isna(f_val) else round(float(f_val), 3),
                    "shap_value": round(val, 4),
                    "direction": direction,
                    "summary": f"{label} ({feat_str}) {direction} forecast by {abs(val):.2f} units.",
                }
            )
        return drivers

    def predict_recursive(
        self,
        history_df: pd.DataFrame,
        future_df: pd.DataFrame,
        compute_shap: bool = True,
    ) -> pd.DataFrame:
        """Predict 28-day horizon step-by-step using predicted lags + known calendar/planned prices."""
        if self.point_model is None:
            raise RuntimeError("LightGBMForecaster must be fitted before predict_recursive.")

        hist = history_df.copy()
        hist["date"] = pd.to_datetime(hist["date"])
        fut = future_df.copy()
        fut["date"] = pd.to_datetime(fut["date"])

        # Keep recent 60 days of history per series to keep recursive feature computation fast
        max_hist_date = hist["date"].max()
        tail_hist = hist[hist["date"] >= max_hist_date - pd.Timedelta(days=60)].copy()
        tail_hist["is_future"] = False

        fut_dates = sorted(fut["date"].unique())
        running_df = tail_hist.copy()
        predictions: list[pd.DataFrame] = []

        for step_date in fut_dates:
            day_slice = fut[fut["date"] == step_date].copy()
            day_slice["units"] = np.nan
            day_slice["is_future"] = True

            combined = pd.concat([running_df, day_slice], ignore_index=True)
            feat_combined = build_features(combined)
            step_rows = feat_combined[feat_combined["date"] == step_date].copy()

            X_step = step_rows[FEATURE_COLUMNS]
            pt = np.maximum(0.0, self.point_model.predict(X_step))
            q10 = np.maximum(0.0, self.q_models[0.1].predict(X_step))
            q50 = np.maximum(q10, self.q_models[0.5].predict(X_step))
            q90 = np.maximum(q50, self.q_models[0.9].predict(X_step))

            shap_vals = self.explainer.shap_values(X_step) if (compute_shap and self.explainer) else None

            out_day = step_rows[["store_id", "item_id", "dept_id", "cat_id"]].copy()
            out_day["state_id"] = step_rows["store_id"].str.split("_").str[0]
            out_day["target_date"] = step_rows["date"].dt.date
            out_day["point"] = pt
            out_day["q10"] = q10
            out_day["q50"] = q50
            out_day["q90"] = q90

            if shap_vals is not None:
                explanations_col = []
                for row_i in range(len(step_rows)):
                    explanations_col.append(self._format_shap_drivers(shap_vals[row_i], X_step.iloc[row_i]))
                out_day["explanations"] = explanations_col
            else:
                out_day["explanations"] = None

            predictions.append(out_day)

            # Feed point predictions into running_df for subsequent day lags
            day_slice = day_slice.sort_values(["store_id", "item_id"]).reset_index(drop=True)
            pt_aligned = out_day.sort_values(["store_id", "item_id"])["point"].to_numpy(dtype=float)
            day_slice["units"] = pt_aligned
            running_df = pd.concat([running_df, day_slice], ignore_index=True)

        return pd.concat(predictions, ignore_index=True)
