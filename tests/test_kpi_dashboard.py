"""Tests for public-data KPI dashboard alerting (maturity level 5 path)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ml.kpi_dashboard.alerting import (
    ConformalResidualAlerter,
    IsolationForestBaseline,
    RollingZScoreBaseline,
    alert_metrics,
    build_steel_features,
    chronological_splits,
)

ROOT = Path(__file__).resolve().parents[1]
STEEL = ROOT / "data" / "raw" / "uci_steel" / "Steel_industry_data.csv"
CCPP = ROOT / "data" / "raw" / "uci_ccpp" / "Folds5x2_pp.csv"


@pytest.mark.skipif(not STEEL.exists(), reason="steel dataset not downloaded")
def test_steel_features_and_conformal_coverage():
    df = pd.read_csv(STEEL)
    df["date_parsed"] = pd.to_datetime(df["date"], dayfirst=True)
    df = df.sort_values("date_parsed").reset_index(drop=True).iloc[:5000]
    splits = chronological_splits(df)
    X_tr, cols = build_steel_features(splits.train)
    X_ca, _ = build_steel_features(splits.calib)
    X_te, _ = build_steel_features(splits.test)
    assert len(cols) >= 9
    y_tr = splits.train["Usage_kWh"].to_numpy(float)
    y_ca = splits.calib["Usage_kWh"].to_numpy(float)
    y_te = splits.test["Usage_kWh"].to_numpy(float)
    model = ConformalResidualAlerter(alpha=0.1).fit(X_tr, y_tr, X_ca, y_ca)
    alerts, stats = model.predict_alerts(X_te, y_te)
    assert 0.85 <= stats["coverage"] <= 1.0
    assert stats["mae"] >= 0.0
    m = alert_metrics(y_te, alerts)
    assert m["n"] == len(y_te)


def test_baselines_smoke():
    rng = np.random.default_rng(0)
    y = rng.normal(size=300)
    y[250:] += 6.0
    z = RollingZScoreBaseline(window=48, z_thresh=3.0).fit(y[:200])
    alerts = z.predict_alerts(y[200:])
    assert alerts.dtype == bool
    assert alerts.any()

    X = rng.normal(size=(400, 5))
    X[350:] += 5.0
    forest = IsolationForestBaseline(contamination=0.05, random_state=0).fit(X[:300])
    a2 = forest.predict_alerts(X[300:])
    assert a2.dtype == bool


@pytest.mark.skipif(not CCPP.exists(), reason="ccpp dataset not downloaded")
def test_ccpp_external_soft_sensor():
    df = pd.read_csv(CCPP)
    X = df[["AT", "V", "AP", "RH"]].to_numpy(float)
    y = df["PE"].to_numpy(float)
    n = len(y)
    tr, ca, te = int(0.6 * n), int(0.8 * n), n
    model = ConformalResidualAlerter(alpha=0.1).fit(X[:tr], y[:tr], X[tr:ca], y[tr:ca])
    _, stats = model.predict_alerts(X[ca:te], y[ca:te])
    assert stats["coverage"] >= 0.85
    assert stats["mae"] < 10.0
