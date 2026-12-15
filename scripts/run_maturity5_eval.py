#!/usr/bin/env python3
"""One-command maturity level 5 evaluation on real public industrial KPIs.

Produces results/results.json and results/figures/*.png from real runs only.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

from ml.kpi_dashboard.alerting import (
    ConformalResidualAlerter,
    IsolationForestBaseline,
    RollingZScoreBaseline,
    alert_metrics,
    build_steel_features,
    chronological_splits,
    synthetic_spike_labels,
)

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "results"
FIG = OUT / "figures"
ALPHA = 0.10
RNG = 42


def _load_steel() -> pd.DataFrame:
    path = RAW / "uci_steel" / "Steel_industry_data.csv"
    df = pd.read_csv(path)
    df["date_parsed"] = pd.to_datetime(df["date"], dayfirst=True)
    df = df.sort_values("date_parsed").reset_index(drop=True)
    return df


def _load_ccpp() -> pd.DataFrame:
    return pd.read_csv(RAW / "uci_ccpp" / "Folds5x2_pp.csv")


def _plot_usage_replay(dates, y, lo, hi, alerts, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(10, 4.2))
    ax.plot(dates, y, color="#1f4e5f", lw=0.6, label="Usage_kWh")
    ax.fill_between(dates, lo, hi, color="#7aa6b3", alpha=0.35, label="Conformal band")
    if alerts.any():
        ax.scatter(dates[alerts], y[alerts], s=10, c="#c45c26", label="Alert", zorder=5)
    ax.set_xlabel("Time")
    ax.set_ylabel("Usage (kWh / 15 min)")
    ax.set_title("Steel KPI replay — conformal Usage_kWh alerts (held-out)")
    ax.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _plot_far_bars(metrics: dict, path: Path) -> None:
    names = list(metrics.keys())
    vals = [metrics[k]["false_alert_rate"] for k in names]
    fig, ax = plt.subplots(figsize=(7.2, 4))
    colors = ["#1f4e5f", "#5c7a6e", "#c45c26"]
    ax.bar(names, vals, color=colors[: len(names)])
    ax.axhline(ALPHA, color="#333333", ls="--", lw=1, label=f"target α={ALPHA}")
    ax.set_ylabel("False alert rate")
    ax.set_title("Held-out false-alert rates (steel Usage_kWh)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _plot_coverage(cov_by_load: dict, path: Path) -> None:
    labels = list(cov_by_load.keys())
    cov = [cov_by_load[k]["coverage"] for k in labels]
    fig, ax = plt.subplots(figsize=(7.2, 4))
    ax.bar(labels, cov, color="#1f4e5f")
    ax.axhline(1 - ALPHA, color="#c45c26", ls="--", lw=1, label="1−α")
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("Empirical coverage")
    ax.set_title("Leave-one-Load_Type-out coverage")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def eval_steel() -> dict:
    df = _load_steel()
    splits = chronological_splits(df)
    X_train, _ = build_steel_features(splits.train)
    X_calib, _ = build_steel_features(splits.calib)
    X_test, _ = build_steel_features(splits.test)
    y_train = splits.train["Usage_kWh"].to_numpy(dtype=float)
    y_calib = splits.calib["Usage_kWh"].to_numpy(dtype=float)
    y_test = splits.test["Usage_kWh"].to_numpy(dtype=float)
    y_co2_train = splits.train["CO2(tCO2)"].to_numpy(dtype=float)
    y_co2_calib = splits.calib["CO2(tCO2)"].to_numpy(dtype=float)
    y_co2_test = splits.test["CO2(tCO2)"].to_numpy(dtype=float)

    # Conformal Usage
    t0 = time.perf_counter()
    conf = ConformalResidualAlerter(alpha=ALPHA).fit(X_train, y_train, X_calib, y_calib)
    alerts, stats = conf.predict_alerts(X_test, y_test)
    pred, lo, hi = conf.predict(X_test)
    latency_ms = (time.perf_counter() - t0) * 1000.0 / max(1, len(y_test))

    spike = synthetic_spike_labels(y_test, z=3.5)
    conf_metrics = alert_metrics(y_test, alerts, anomaly_truth=spike)
    conf_metrics.update(stats)

    # Baselines
    zbase = RollingZScoreBaseline(window=96, z_thresh=3.0).fit(y_train)
    z_alerts = zbase.predict_alerts(y_test)
    z_metrics = alert_metrics(y_test, z_alerts, anomaly_truth=spike)

    iforest = IsolationForestBaseline(contamination=ALPHA, random_state=RNG).fit(X_train)
    if_alerts = iforest.predict_alerts(X_test)
    if_metrics = alert_metrics(y_test, if_alerts, anomaly_truth=spike)

    # CO2 soft-sensor conformal
    conf_co2 = ConformalResidualAlerter(alpha=ALPHA).fit(X_train, y_co2_train, X_calib, y_co2_calib)
    co2_alerts, co2_stats = conf_co2.predict_alerts(X_test, y_co2_test)

    # Leave-one-Load_Type-out
    loo: dict = {}
    for load in sorted(df["Load_Type"].astype(str).unique()):
        train_df = df[df["Load_Type"].astype(str) != load]
        test_df = df[df["Load_Type"].astype(str) == load]
        # nested chronological calib inside train_df
        nested = chronological_splits(train_df.reset_index(drop=True), 0.80, 0.20)
        Xt, _ = build_steel_features(nested.train)
        Xc, _ = build_steel_features(nested.calib)
        Xs, _ = build_steel_features(test_df.reset_index(drop=True))
        yt = nested.train["Usage_kWh"].to_numpy(dtype=float)
        yc = nested.calib["Usage_kWh"].to_numpy(dtype=float)
        ys = test_df["Usage_kWh"].to_numpy(dtype=float)
        model = ConformalResidualAlerter(alpha=ALPHA).fit(Xt, yt, Xc, yc)
        _, st = model.predict_alerts(Xs, ys)
        loo[load] = {"n": int(len(ys)), **st}

    # Figures
    FIG.mkdir(parents=True, exist_ok=True)
    dates = splits.test["date_parsed"].to_numpy()
    _plot_usage_replay(dates, y_test, lo, hi, alerts, FIG / "fig1_usage_conformal_replay.png")
    _plot_far_bars(
        {
            "Conformal": conf_metrics,
            "RollingZ": z_metrics,
            "IForest": if_metrics,
        },
        FIG / "fig2_false_alert_rates.png",
    )
    _plot_coverage(loo, FIG / "fig3_loo_load_type_coverage.png")

    # Multi-KPI dashboard traffic-light summary on held-out (informational)
    kpi_means = {c: float(splits.test[c].mean()) for c in ["Usage_kWh", "CO2(tCO2)"]}
    kpi_alert_share = {
        "Usage_kWh": float(np.mean(alerts)),
        "CO2(tCO2)": float(np.mean(co2_alerts)),
    }

    return {
        "dataset": "UCI Steel Industry Energy Consumption",
        "n_total": int(len(df)),
        "splits": {
            "train": int(len(splits.train)),
            "calib": int(len(splits.calib)),
            "test": int(len(splits.test)),
        },
        "usage_kwh_conformal": conf_metrics,
        "usage_kwh_baselines": {
            "rolling_zscore": z_metrics,
            "isolation_forest": if_metrics,
        },
        "co2_conformal": {**alert_metrics(y_co2_test, co2_alerts), **co2_stats},
        "leave_one_load_type_out": loo,
        "operational_replay": {
            "mean_infer_latency_ms_per_row": latency_ms,
            "usage_alert_rate": float(np.mean(alerts)),
            "co2_alert_rate": float(np.mean(co2_alerts)),
            "spike_proxy_prevalence": float(np.mean(spike)),
        },
        "dashboard_kpi_summary": {
            "heldout_means": kpi_means,
            "heldout_alert_share": kpi_alert_share,
        },
    }


def eval_ccpp_external() -> dict:
    """External utilities soft-sensor on Combined Cycle Power Plant (domain transfer)."""
    df = _load_ccpp()
    X = df[["AT", "V", "AP", "RH"]].to_numpy(dtype=float)
    y = df["PE"].to_numpy(dtype=float)
    X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=0.25, random_state=RNG)
    X_tr, X_ca, y_tr, y_ca = train_test_split(X_tr, y_tr, test_size=0.2, random_state=RNG)

    conf = ConformalResidualAlerter(alpha=ALPHA).fit(X_tr, y_tr, X_ca, y_ca)
    alerts, stats = conf.predict_alerts(X_te, y_te)
    spike = synthetic_spike_labels(y_te, z=3.0)
    metrics = alert_metrics(y_te, alerts, anomaly_truth=spike)
    metrics.update(stats)

    # figure
    pred, lo, hi = conf.predict(X_te)
    order = np.argsort(y_te)
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    ax.plot(y_te[order], color="#1f4e5f", lw=0.8, label="PE true")
    ax.plot(pred[order], color="#5c7a6e", lw=0.8, label="PE pred")
    ax.fill_between(np.arange(len(order)), lo[order], hi[order], color="#7aa6b3", alpha=0.3)
    ax.set_title("External CCPP PE conformal check (sorted held-out)")
    ax.set_xlabel("Sorted test index")
    ax.set_ylabel("PE (MW)")
    ax.legend(fontsize=8)
    fig.tight_layout()
    FIG.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG / "fig4_ccpp_external_pe.png", dpi=160)
    plt.close(fig)

    return {
        "dataset": "UCI Combined Cycle Power Plant",
        "n_total": int(len(df)),
        "n_test": int(len(y_te)),
        "note": "Domain-transfer utilities soft-sensor; not steel plant data and not Abadan SCADA.",
        "pe_conformal": metrics,
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    steel = eval_steel()
    ccpp = eval_ccpp_external()
    payload = {
        "product": "abadan-dash",
        "product_name": "Petrochemical Smart Operations Dashboard",
        "maturity_level": 5,
        "maturity_claim": (
            "maturity level 5 — integrated operations-dashboard KPI alerting prototype "
            "validated on real UCI Steel Industry Energy Consumption (temporal held-out + "
            "leave-one-Load_Type-out) with conformal false-alarm control and baselines, "
            "plus external utilities soft-sensor check on UCI Combined Cycle Power Plant. "
            "Not plant SCADA deployment and not closed-loop control."
        ),
        "alpha": ALPHA,
        "run_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "primary": steel,
        "external_validation": {"uci_ccpp": ccpp},
        "figures": [
            "figures/fig1_usage_conformal_replay.png",
            "figures/fig2_false_alert_rates.png",
            "figures/fig3_loo_load_type_coverage.png",
            "figures/fig4_ccpp_external_pe.png",
        ],
        "limits": [
            "Public industrial teaching datasets — not Abadan petrochemical plant tags.",
            "Spike labels are statistical proxies, not annotated equipment faults.",
            "CCPP external set is domain transfer (power plant PE), not identical KPI schema.",
            "No claim of live DCS integration, operator certification, or closed-loop control.",
        ],
    }
    out_path = OUT / "results.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps({"wrote": str(out_path), "usage_mae": steel["usage_kwh_conformal"]["mae"],
                      "usage_coverage": steel["usage_kwh_conformal"]["coverage"],
                      "usage_far": steel["usage_kwh_conformal"]["false_alert_rate"],
                      "ccpp_coverage": ccpp["pe_conformal"]["coverage"]}, indent=2))


if __name__ == "__main__":
    main()
