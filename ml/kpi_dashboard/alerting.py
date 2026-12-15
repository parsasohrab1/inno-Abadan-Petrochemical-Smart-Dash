"""Offline KPI alerting for operations-dashboard decision support.

Evaluates residual conformal alerts and baselines on public industrial time
series. Intended for software validation only — not plant closed-loop control.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler


KPI_COLUMNS = [
    "Usage_kWh",
    "Lagging_Current_Reactive.Power_kVarh",
    "Leading_Current_Reactive_Power_kVarh",
    "CO2(tCO2)",
    "Lagging_Current_Power_Factor",
    "Leading_Current_Power_Factor",
]


@dataclass
class SplitBundle:
    train: pd.DataFrame
    calib: pd.DataFrame
    test: pd.DataFrame


def chronological_splits(
    df: pd.DataFrame,
    train_frac: float = 0.70,
    calib_frac: float = 0.15,
) -> SplitBundle:
    """Time-ordered split; remainder is held-out test."""
    n = len(df)
    i_train = int(n * train_frac)
    i_calib = int(n * (train_frac + calib_frac))
    return SplitBundle(
        train=df.iloc[:i_train].copy(),
        calib=df.iloc[i_train:i_calib].copy(),
        test=df.iloc[i_calib:].copy(),
    )


LOAD_TYPES = ("Light_Load", "Medium_Load", "Maximum_Load")


def build_steel_features(
    df: pd.DataFrame,
    load_types: tuple[str, ...] = LOAD_TYPES,
) -> tuple[np.ndarray, list[str]]:
    """Feature matrix for steel KPI soft-sensing / residual alerts.

    Load-type one-hots use a fixed vocabulary so train/calib/test/LOO matrices align.
    """
    out = df.copy()
    ts = pd.to_datetime(out["date"], dayfirst=True, errors="coerce")
    out["hour"] = ts.dt.hour.astype(float)
    out["month"] = ts.dt.month.astype(float)
    out["dow"] = ts.dt.day_of_week.astype(float)
    out["is_weekend"] = (out["WeekStatus"].astype(str).str.lower() == "weekend").astype(float)
    load = out["Load_Type"].astype(str)
    load_dummies = pd.DataFrame(
        {f"load_{lt}": (load == lt).astype(float) for lt in load_types},
        index=out.index,
    )
    feature_cols = [
        "Lagging_Current_Reactive.Power_kVarh",
        "Leading_Current_Reactive_Power_kVarh",
        "Lagging_Current_Power_Factor",
        "Leading_Current_Power_Factor",
        "NSM",
        "hour",
        "month",
        "dow",
        "is_weekend",
    ]
    X = pd.concat([out[feature_cols], load_dummies], axis=1).astype(float)
    return X.to_numpy(dtype=float), list(X.columns)


def _coverage(y_true: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> float:
    return float(np.mean((y_true >= lo) & (y_true <= hi)))


def alert_metrics(
    y_true: np.ndarray,
    alert: np.ndarray,
    *,
    anomaly_truth: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute false-alert rate and optional detection metrics."""
    alert = np.asarray(alert, dtype=bool)
    n = len(alert)
    far = float(np.mean(alert)) if anomaly_truth is None else float(
        np.mean(alert[~anomaly_truth]) if (~anomaly_truth).any() else 0.0
    )
    out: dict[str, Any] = {
        "n": int(n),
        "alert_rate": float(np.mean(alert)),
        "false_alert_rate": far,
        "n_alerts": int(alert.sum()),
    }
    if anomaly_truth is not None:
        truth = np.asarray(anomaly_truth, dtype=bool)
        tp = int(np.sum(alert & truth))
        fp = int(np.sum(alert & ~truth))
        fn = int(np.sum(~alert & truth))
        tn = int(np.sum(~alert & ~truth))
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        out.update(
            {
                "precision": precision,
                "recall": recall,
                "f1": (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
            }
        )
    return out


class RollingZScoreBaseline:
    """Univariate rolling z-score KPI alert (dashboard-style threshold)."""

    def __init__(self, window: int = 96, z_thresh: float = 3.0) -> None:
        self.window = window
        self.z_thresh = z_thresh

    def fit(self, y: np.ndarray) -> RollingZScoreBaseline:
        self._history = np.asarray(y, dtype=float).copy()
        return self

    def predict_alerts(self, y: np.ndarray) -> np.ndarray:
        series = np.concatenate([self._history, np.asarray(y, dtype=float)])
        alerts = np.zeros(len(y), dtype=bool)
        for i in range(len(y)):
            j = len(self._history) + i
            w = series[max(0, j - self.window) : j]
            if len(w) < 10:
                continue
            mu, sigma = float(np.mean(w)), float(np.std(w))
            if sigma < 1e-9:
                continue
            alerts[i] = abs((series[j] - mu) / sigma) >= self.z_thresh
        return alerts


class IsolationForestBaseline:
    def __init__(self, contamination: float = 0.05, random_state: int = 42) -> None:
        self.contamination = contamination
        self.random_state = random_state
        self._scaler = StandardScaler()
        self._model = IsolationForest(
            contamination=contamination,
            random_state=random_state,
            n_estimators=200,
            n_jobs=1,
        )

    def fit(self, X: np.ndarray) -> IsolationForestBaseline:
        Xs = self._scaler.fit_transform(X)
        self._model.fit(Xs)
        return self

    def predict_alerts(self, X: np.ndarray) -> np.ndarray:
        Xs = self._scaler.transform(X)
        return self._model.predict(Xs) == -1


class ConformalResidualAlerter:
    """Ridge soft-sensor + absolute residual conformal interval alerts."""

    def __init__(self, alpha: float = 0.1, ridge_alpha: float = 1.0) -> None:
        self.alpha = alpha
        self.ridge_alpha = ridge_alpha
        self._scaler = StandardScaler()
        self._model = Ridge(alpha=ridge_alpha)
        self.q_: float | None = None

    def fit(self, X_train: np.ndarray, y_train: np.ndarray, X_calib: np.ndarray, y_calib: np.ndarray) -> ConformalResidualAlerter:
        Xs = self._scaler.fit_transform(X_train)
        self._model.fit(Xs, y_train)
        pred_c = self._model.predict(self._scaler.transform(X_calib))
        scores = np.abs(y_calib - pred_c)
        # split conformal quantile
        n = len(scores)
        q_level = min(1.0, np.ceil((n + 1) * (1 - self.alpha)) / n)
        self.q_ = float(np.quantile(scores, q_level, method="higher"))
        return self

    def predict(self, X: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        assert self.q_ is not None
        pred = self._model.predict(self._scaler.transform(X))
        lo = pred - self.q_
        hi = pred + self.q_
        return pred, lo, hi

    def predict_alerts(self, X: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, dict[str, float]]:
        pred, lo, hi = self.predict(X)
        alert = (y < lo) | (y > hi)
        mae = float(np.mean(np.abs(y - pred)))
        rmse = float(np.sqrt(np.mean((y - pred) ** 2)))
        stats = {
            "mae": mae,
            "rmse": rmse,
            "coverage": _coverage(y, lo, hi),
            "conformal_q": float(self.q_),
            "target_coverage": 1.0 - self.alpha,
        }
        return alert, stats


def synthetic_spike_labels(y: np.ndarray, z: float = 3.5) -> np.ndarray:
    """Proxy 'incident' labels: extreme univariate spikes vs global distribution.

    Used only to compare detector ranking — not plant fault ground truth.
    """
    mu, sigma = float(np.mean(y)), float(np.std(y))
    if sigma < 1e-12:
        return np.zeros(len(y), dtype=bool)
    return np.abs((y - mu) / sigma) >= z
