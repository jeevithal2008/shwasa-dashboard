"""
SHWASA Module 4 — Leakage-Free PM2.5 Next-Hour Forecasting Training Script.

Loads `data/merged_cpcb_training.csv`, engineers strictly causal station-level
features without global `dropna()`, trains and compares multiple regression
pipelines on a chronological 2023-2025 vs 2025-2026 split, evaluates overall
and per-station metrics, and saves the best pipeline, metrics JSON, and a
markdown training report.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (
    ExtraTreesRegressor,
    HistGradientBoostingRegressor,
    RandomForestRegressor,
)
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder

from forecaster import (
    CATEGORICAL_COLS,
    FEATURE_COLS,
    NUMERIC_COLS,
    clear_model_cache,
    predict_next_hour,
)

BASE_DIR = Path(__file__).parent
DATA_PATH = BASE_DIR / "data" / "merged_cpcb_training.csv"
MODEL_DIR = BASE_DIR / "models"
MODEL_PATH = MODEL_DIR / "pm25_forecaster.joblib"
METRICS_PATH = MODEL_DIR / "metrics.json"
REPORT_PATH = MODEL_DIR / "training_report.md"

TRAIN_CUTOFF = "2025-11-01 00:00:00"
MODEL_VERSION = "1.0.0"
WEATHER_COLS = ["temperature", "humidity", "wind_speed", "wind_direction"]


def compute_metrics(y_true: pd.Series | np.ndarray, y_pred: np.ndarray) -> dict[str, float]:
    """Compute MAE, RMSE, and R2 for regression predictions."""
    return {
        "mae": round(float(mean_absolute_error(y_true, y_pred)), 4),
        "rmse": round(float(root_mean_squared_error(y_true, y_pred)), 4),
        "r2": round(float(r2_score(y_true, y_pred)), 4),
    }


def prepare_dataset(csv_path: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    """
    Load raw CPCB CSV and perform leakage-free feature engineering.

    - Never calls global `dropna()`.
    - Computes lags, rolling mean, diff, and target strictly within contiguous
      1-hour segments per station (never across stations or 8-month gaps).
    - Applies short-gap forward fill (limit=2) on weather columns strictly within
      each station and winter segment.
    """
    raw_df = pd.read_csv(csv_path)
    initial_rows = len(raw_df)
    raw_missing_pct = {
        col: round(float(raw_df[col].isna().mean() * 100.0), 2)
        for col in ["pm25", *WEATHER_COLS]
    }

    df = raw_df.copy()
    df["ts"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values(["cpcb_site_code", "ts"]).reset_index(drop=True)

    # Start a new segment whenever consecutive rows for a station are not 1 hour apart.
    time_diff = df.groupby("cpcb_site_code")["ts"].diff()
    df["segment_id"] = (time_diff != pd.Timedelta(hours=1)).cumsum()

    # Short-gap causal forward fill (limit=2 hours) within same station & winter segment.
    for col in WEATHER_COLS:
        df[col] = df.groupby(["cpcb_site_code", "segment_id"], sort=False)[col].ffill(limit=2)

    after_ffill_missing_pct = {
        col: round(float(df[col].isna().mean() * 100.0), 2)
        for col in ["pm25", *WEATHER_COLS]
    }

    grp = df.groupby(["cpcb_site_code", "segment_id"], sort=False)
    df["pm25_lag_1h"] = grp["pm25"].shift(1)
    df["pm25_lag_2h"] = grp["pm25"].shift(2)
    df["pm25_lag_3h"] = grp["pm25"].shift(3)
    df["pm25_rolling_mean_3h"] = grp["pm25"].transform(
        lambda s: s.rolling(window=3, min_periods=1).mean()
    )
    df["pm25_diff_1h"] = df["pm25"] - df["pm25_lag_1h"]
    df["target_pm25_1h"] = grp["pm25"].shift(-1)

    df["hour"] = df["ts"].dt.hour
    df["day_of_week"] = df["ts"].dt.day_of_week
    df["month"] = df["ts"].dt.month
    df["hour_sin"] = np.sin(2.0 * np.pi * df["hour"] / 24.0)
    df["hour_cos"] = np.cos(2.0 * np.pi * df["hour"] / 24.0)

    # Drop ONLY rows where target_pm25_1h is NaN.
    dropped_target_nan = int(df["target_pm25_1h"].isna().sum())
    df_valid = df[df["target_pm25_1h"].notna()].copy()

    audit = {
        "initial_rows": initial_rows,
        "dropped_missing_target": dropped_target_nan,
        "retained_total_rows": len(df_valid),
        "raw_missing_pct": raw_missing_pct,
        "after_ffill_missing_pct": after_ffill_missing_pct,
    }
    return df_valid, audit


def build_pipelines() -> dict[str, Pipeline]:
    """Create scikit-learn ColumnTransformer + model Pipelines."""
    native_nan_preprocessor = ColumnTransformer(
        transformers=[
            ("station", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_COLS),
            ("numeric", "passthrough", NUMERIC_COLS),
        ],
        remainder="drop",
    )

    imputed_preprocessor = ColumnTransformer(
        transformers=[
            ("station", OneHotEncoder(handle_unknown="ignore", sparse_output=False), CATEGORICAL_COLS),
            ("numeric", SimpleImputer(strategy="median", add_indicator=True), NUMERIC_COLS),
        ],
        remainder="drop",
    )

    return {
        "HistGradientBoostingRegressor": Pipeline(
            steps=[
                ("preprocessor", native_nan_preprocessor),
                (
                    "regressor",
                    HistGradientBoostingRegressor(
                        max_iter=250,
                        learning_rate=0.05,
                        max_leaf_nodes=31,
                        min_samples_leaf=10,
                        l2_regularization=1.0,
                        early_stopping=False,
                        random_state=42,
                    ),
                ),
            ]
        ),
        "RandomForestRegressor": Pipeline(
            steps=[
                ("preprocessor", imputed_preprocessor),
                (
                    "regressor",
                    RandomForestRegressor(
                        n_estimators=120,
                        max_depth=16,
                        min_samples_leaf=5,
                        n_jobs=-1,
                        random_state=42,
                    ),
                ),
            ]
        ),
        "ExtraTreesRegressor": Pipeline(
            steps=[
                ("preprocessor", imputed_preprocessor),
                (
                    "regressor",
                    ExtraTreesRegressor(
                        n_estimators=120,
                        max_depth=18,
                        min_samples_leaf=5,
                        n_jobs=-1,
                        random_state=42,
                    ),
                ),
            ]
        ),
    }


def evaluate_per_station(
    test_df: pd.DataFrame,
    y_pred: np.ndarray,
) -> list[dict[str, Any]]:
    """Compute per-station MAE, RMSE, and R2 sorted alphabetically by station_code."""
    eval_df = test_df[["station_code", "cpcb_site_code", "target_pm25_1h"]].copy()
    eval_df["y_pred"] = y_pred

    rows: list[dict[str, Any]] = []
    for (station_code, site_code), grp in eval_df.groupby(["station_code", "cpcb_site_code"]):
        metrics = compute_metrics(grp["target_pm25_1h"], grp["y_pred"].to_numpy())
        rows.append(
            {
                "station_code": station_code,
                "cpcb_site_code": site_code,
                "test_rows": int(len(grp)),
                **metrics,
            }
        )
    rows.sort(key=lambda r: r["station_code"])
    return rows


def format_markdown_report(summary: dict[str, Any]) -> str:
    """Render the structured training & evaluation summary as Markdown."""
    audit = summary["row_retention_audit"]
    missing = summary["missing_value_strategy"]
    models = summary["model_comparison"]
    winner_name = summary["winner_model"]
    per_station = summary["per_station_breakdown"]
    importances = summary["top_feature_importances"]
    smoke = summary["smoke_tests"]

    lines = [
        "# SHWASA Module 4 — PM2.5 Forecasting Training Report",
        "",
        "## 1. Row Retention Audit",
        f"- **Initial dataset rows:** {audit['initial_rows']:,}",
        f"- **Rows dropped (`target_pm25_1h` is NaN):** {audit['dropped_missing_target']:,}",
        f"- **Total retained rows:** {audit['retained_total_rows']:,} "
        f"({audit['retained_total_rows'] / audit['initial_rows'] * 100:.2f}%)",
        f"- **Train split (Nov 2023–Feb 2025):** {audit['train_rows']:,} rows "
        f"({audit['train_min_ts']} to {audit['train_max_ts']})",
        f"- **Test split (Nov 2025–Feb 2026):** {audit['test_rows']:,} rows "
        f"({audit['test_min_ts']} to {audit['test_max_ts']})",
        "- **Global `dropna()` used:** No — zero rows were dropped for missing weather or lag features.",
        "",
        "## 2. Missing-Value Strategy",
        "1. **Causal short-gap weather fill:** Applied forward-fill capped at `limit=2` hours strictly within each `(cpcb_site_code, segment_id)` (never across stations or the 8-month seasonal gaps).",
        "2. **Model-level missing handling:**",
        "   - `HistGradientBoostingRegressor`: native `NaN` split routing (`passthrough` numeric features).",
        "   - `RandomForestRegressor` & `ExtraTreesRegressor`: `SimpleImputer(strategy='median', add_indicator=True)` fit strictly on the training split inside `sklearn.pipeline.Pipeline`.",
        "3. **Inference (`forecaster.py`):** Maps `None` inputs to `np.nan` and computes `pm25_rolling_mean_3h` over available `[pm25, pm25_lag_1h, pm25_lag_2h]` values without dropping or failing.",
        "",
        "| Feature | Raw Missing % | After `ffill(limit=2)` % | Training/Inference Handling |",
        "|---|---:|---:|---|",
        f"| `pm25` | {audit['raw_missing_pct']['pm25']:.2f}% | {audit['after_ffill_missing_pct']['pm25']:.2f}% | Retained (not ffilled); native NaN / imputer+indicator |",
    ]
    for col in WEATHER_COLS:
        lines.append(
            f"| `{col}` | {audit['raw_missing_pct'][col]:.2f}% | "
            f"{audit['after_ffill_missing_pct'][col]:.2f}% | {missing['weather']} |"
        )
    lines.extend(
        [
            f"| `pm25_lag_1h/2h/3h`, `pm25_diff_1h` | — | — | {missing['lags']} |",
            f"| `pm25_rolling_mean_3h` | — | — | {missing['rolling']} |",
            "",
            "## 3. Model Comparison Table (2025–2026 Test Split)",
            "",
            "| Model | Test Rows | MAE (µg/m³) | RMSE (µg/m³) | R² | Selected |",
            "|---|---:|---:|---:|---:|:---:|",
        ]
    )
    for m in models:
        mark = "**WINNER**" if m["model"] == winner_name else ""
        lines.append(
            f"| {m['model']} | {m['test_rows']:,} | {m['mae']:.4f} | {m['rmse']:.4f} | {m['r2']:.4f} | {mark} |"
        )

    matched = summary["matched_baseline_comparison"]
    lines.extend(
        [
            "",
            f"> **Matched-row verification (`pm25` non-NaN subset, n={matched['test_rows']:,}):** "
            f"Persistence MAE={matched['persistence']['mae']:.4f}, RMSE={matched['persistence']['rmse']:.4f}, R²={matched['persistence']['r2']:.4f} vs. "
            f"{winner_name} MAE={matched['winner']['mae']:.4f}, RMSE={matched['winner']['rmse']:.4f}, R²={matched['winner']['r2']:.4f}.",
            "",
            f"## 4. Per-Station Breakdown ({winner_name})",
            "",
            "| Station | CPCB Site Code | Test Rows | MAE (µg/m³) | RMSE (µg/m³) | R² |",
            "|---|---|---:|---:|---:|---:|",
        ]
    )
    for row in per_station:
        lines.append(
            f"| {row['station_code']} | `{row['cpcb_site_code']}` | {row['test_rows']:,} | "
            f"{row['mae']:.4f} | {row['rmse']:.4f} | {row['r2']:.4f} |"
        )

    lines.extend(
        [
            "",
            f"## 5. Top Feature Importances (Permutation MAE Impact on Test Split — {winner_name})",
            "",
            "| Rank | Feature | Mean MAE Increase (µg/m³) | Std |",
            "|---:|---|---:|---:|",
        ]
    )
    for idx, imp in enumerate(importances[:10], start=1):
        lines.append(
            f"| {idx} | `{imp['feature']}` | {imp['importance_mean']:.4f} | {imp['importance_std']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## 6. Inference Smoke Test & Re-run Commands",
            "",
            f"- **Saved model artifact:** `{MODEL_PATH.relative_to(BASE_DIR)}` ({summary['model_size_mb']:.2f} MB)",
            f"- **Full-feature `predict_next_hour()` output:** `{json.dumps(smoke['full_input_output'])}`",
            f"- **Missing-weather/lags `predict_next_hour()` output:** `{json.dumps(smoke['partial_input_output'])}`",
            "",
            "### PowerShell Re-run Commands",
            "```powershell",
            ".\\.venv\\Scripts\\python.exe train_forecaster.py",
            ".\\.venv\\Scripts\\python.exe forecaster.py",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"Training dataset not found at {DATA_PATH}")

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    df_valid, audit = prepare_dataset(DATA_PATH)

    cutoff_ts = pd.Timestamp(TRAIN_CUTOFF)
    train_df = df_valid[df_valid["ts"] < cutoff_ts].copy()
    test_df = df_valid[df_valid["ts"] >= cutoff_ts].copy()

    assert train_df["ts"].max() < test_df["ts"].min(), "Chronological split leakage detected!"

    audit.update(
        {
            "train_rows": int(len(train_df)),
            "test_rows": int(len(test_df)),
            "train_min_ts": str(train_df["ts"].min()),
            "train_max_ts": str(train_df["ts"].max()),
            "test_min_ts": str(test_df["ts"].min()),
            "test_max_ts": str(test_df["ts"].max()),
        }
    )

    X_train = train_df[FEATURE_COLS]
    y_train = train_df["target_pm25_1h"].to_numpy()
    X_test = test_df[FEATURE_COLS]
    y_test = test_df["target_pm25_1h"].to_numpy()

    # Persistence baseline on valid current pm25 rows
    persist_mask = test_df["pm25"].notna().to_numpy()
    y_test_persist = y_test[persist_mask]
    y_pred_persist = test_df.loc[persist_mask, "pm25"].to_numpy()
    persist_metrics = compute_metrics(y_test_persist, y_pred_persist)

    comparison_rows: list[dict[str, Any]] = [
        {
            "model": "Persistence Baseline (t -> t+1)",
            "test_rows": int(persist_mask.sum()),
            **persist_metrics,
        }
    ]

    pipelines = build_pipelines()
    trained_pipelines: dict[str, Pipeline] = {}
    test_predictions: dict[str, np.ndarray] = {}

    for name, pipeline in pipelines.items():
        print(f"Training {name}...")
        pipeline.fit(X_train, y_train)
        preds = np.clip(pipeline.predict(X_test), 0.0, None)
        trained_pipelines[name] = pipeline
        test_predictions[name] = preds
        metrics = compute_metrics(y_test, preds)
        comparison_rows.append(
            {
                "model": name,
                "test_rows": int(len(y_test)),
                **metrics,
            }
        )

    # Select winning ML model by lowest RMSE on 2025-2026 test split
    ml_rows = [r for r in comparison_rows if r["model"] in trained_pipelines]
    winner_row = min(ml_rows, key=lambda r: (r["rmse"], r["mae"]))
    winner_name = winner_row["model"]
    winner_pipeline = trained_pipelines[winner_name]
    winner_preds = test_predictions[winner_name]

    matched_winner_metrics = compute_metrics(y_test_persist, winner_preds[persist_mask])

    joblib.dump(winner_pipeline, MODEL_PATH, compress=3)
    model_size_mb = round(MODEL_PATH.stat().st_size / (1024 * 1024), 4)

    per_station = evaluate_per_station(test_df, winner_preds)

    perm = permutation_importance(
        winner_pipeline,
        X_test,
        y_test,
        n_repeats=5,
        random_state=42,
        scoring="neg_mean_absolute_error",
        n_jobs=1,
    )
    importances = sorted(
        [
            {
                "feature": col,
                "importance_mean": round(float(mean_val), 4),
                "importance_std": round(float(std_val), 4),
            }
            for col, mean_val, std_val in zip(
                FEATURE_COLS, perm.importances_mean, perm.importances_std
            )
        ],
        key=lambda item: item["importance_mean"],
        reverse=True,
    )

    metrics_payload: dict[str, Any] = {
        "model_version": MODEL_VERSION,
        "winner_model": winner_name,
        "model_path": str(MODEL_PATH.relative_to(BASE_DIR)),
        "model_size_mb": model_size_mb,
        "feature_columns": FEATURE_COLS,
        "row_retention_audit": audit,
        "missing_value_strategy": {
            "weather": "Causal ffill(limit=2) within station+season; native NaN / median+indicator in Pipeline",
            "lags": "Strictly 1h consecutive within station+season; native NaN / median+indicator in Pipeline",
            "rolling": "3h causal mean (min_periods=1) over [pm25, lag_1h, lag_2h]",
        },
        "model_comparison": comparison_rows,
        "matched_baseline_comparison": {
            "test_rows": int(persist_mask.sum()),
            "persistence": persist_metrics,
            "winner": matched_winner_metrics,
        },
        "per_station_breakdown": per_station,
        "top_feature_importances": importances,
    }

    with METRICS_PATH.open("w", encoding="utf-8") as fh:
        json.dump(metrics_payload, fh, indent=2)

    clear_model_cache()
    full_smoke = predict_next_hour(
        {
            "cpcb_site_code": "site_1553",
            "timestamp": "2026-01-15 08:00:00",
            "pm25": 48.5,
            "temperature": 19.4,
            "humidity": 72.0,
            "wind_speed": 0.9,
            "wind_direction": 135.0,
            "pm25_lag_1h": 45.2,
            "pm25_lag_2h": 42.0,
            "pm25_lag_3h": 39.8,
        }
    )
    partial_smoke = predict_next_hour(
        {
            "cpcb_site_code": "site_1558",
            "timestamp": "2026-01-15 21:00:00",
            "pm25": 61.0,
            "temperature": None,
            "humidity": None,
            "wind_speed": None,
            "wind_direction": None,
            "pm25_lag_1h": 58.0,
            "pm25_lag_2h": None,
            "pm25_lag_3h": None,
        }
    )
    metrics_payload["smoke_tests"] = {
        "full_input_output": full_smoke,
        "partial_input_output": partial_smoke,
    }

    with METRICS_PATH.open("w", encoding="utf-8") as fh:
        json.dump(metrics_payload, fh, indent=2)

    report_md = format_markdown_report(metrics_payload)
    REPORT_PATH.write_text(report_md, encoding="utf-8")
    print("\n" + report_md)


if __name__ == "__main__":
    main()
