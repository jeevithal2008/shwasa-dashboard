"""
SHWASA Module 4 — PM2.5 Next-Hour Inference Module.

Exposes `predict_next_hour(input_data: dict) -> dict` for clean integration
with the main Streamlit dashboard (`app.py`).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd

MODEL_PATH = Path(__file__).parent / "models" / "pm25_forecaster.joblib"
METRICS_PATH = Path(__file__).parent / "models" / "metrics.json"
TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"

CATEGORICAL_COLS = ["cpcb_site_code"]
NUMERIC_COLS = [
    "pm25",
    "pm25_lag_1h",
    "pm25_lag_2h",
    "pm25_lag_3h",
    "pm25_rolling_mean_3h",
    "pm25_diff_1h",
    "temperature",
    "humidity",
    "wind_speed",
    "wind_direction",
    "hour",
    "day_of_week",
    "month",
    "hour_sin",
    "hour_cos",
]
FEATURE_COLS = CATEGORICAL_COLS + NUMERIC_COLS


def _to_float_or_nan(value: Any) -> float:
    """Convert numeric input to float, mapping None or invalid values to NaN."""
    if value is None:
        return np.nan
    try:
        num = float(value)
        return num if np.isfinite(num) else np.nan
    except (TypeError, ValueError):
        return np.nan


def _parse_timestamp(ts_str: str | None) -> datetime:
    """Parse an IST timestamp string (`YYYY-MM-DD HH:00:00`) or ISO string."""
    if not ts_str:
        return datetime.now().replace(minute=0, second=0, microsecond=0)
    try:
        return datetime.strptime(str(ts_str).strip(), TIMESTAMP_FMT)
    except ValueError:
        return pd.to_datetime(ts_str).to_pydatetime()


@lru_cache(maxsize=1)
def _load_model_and_version() -> tuple[Any, str]:
    """Load the trained scikit-learn Pipeline and model version if available."""
    if not MODEL_PATH.exists():
        return None, "persistence-fallback"

    pipeline = joblib.load(MODEL_PATH)
    version = "1.0.0"
    if METRICS_PATH.exists():
        try:
            with METRICS_PATH.open("r", encoding="utf-8") as fh:
                metrics = json.load(fh)
            version = str(metrics.get("model_version", version))
        except (OSError, ValueError, TypeError):
            pass
    return pipeline, version


def clear_model_cache() -> None:
    """Clear the cached model so a newly trained artifact is loaded."""
    _load_model_and_version.cache_clear()


def _build_feature_frame(input_data: dict[str, Any], ts: datetime) -> pd.DataFrame:
    """Build a single-row DataFrame matching the training pipeline's feature schema."""
    pm25 = _to_float_or_nan(input_data.get("pm25"))
    lag_1h = _to_float_or_nan(input_data.get("pm25_lag_1h"))
    lag_2h = _to_float_or_nan(input_data.get("pm25_lag_2h"))
    lag_3h = _to_float_or_nan(input_data.get("pm25_lag_3h"))

    rolling_vals = [v for v in (pm25, lag_1h, lag_2h) if not np.isnan(v)]
    rolling_mean_3h = float(np.mean(rolling_vals)) if rolling_vals else np.nan
    diff_1h = pm25 - lag_1h if (not np.isnan(pm25) and not np.isnan(lag_1h)) else np.nan

    hour = ts.hour
    row = {
        "cpcb_site_code": str(input_data.get("cpcb_site_code") or "unknown"),
        "pm25": pm25,
        "pm25_lag_1h": lag_1h,
        "pm25_lag_2h": lag_2h,
        "pm25_lag_3h": lag_3h,
        "pm25_rolling_mean_3h": rolling_mean_3h,
        "pm25_diff_1h": diff_1h,
        "temperature": _to_float_or_nan(input_data.get("temperature")),
        "humidity": _to_float_or_nan(input_data.get("humidity")),
        "wind_speed": _to_float_or_nan(input_data.get("wind_speed")),
        "wind_direction": _to_float_or_nan(input_data.get("wind_direction")),
        "hour": hour,
        "day_of_week": ts.weekday(),
        "month": ts.month,
        "hour_sin": float(np.sin(2.0 * np.pi * hour / 24.0)),
        "hour_cos": float(np.cos(2.0 * np.pi * hour / 24.0)),
    }
    return pd.DataFrame([row], columns=FEATURE_COLS)


def predict_next_hour(input_data: dict[str, Any]) -> dict[str, Any]:
    """
    Predict next-hour PM2.5 concentration (µg/m³) for a CPCB monitoring station.

    Args:
        input_data: Dictionary containing `cpcb_site_code`, `timestamp`, `pm25`,
            optional weather fields (`temperature`, `humidity`, `wind_speed`,
            `wind_direction`), and optional lag fields (`pm25_lag_1h`,
            `pm25_lag_2h`, `pm25_lag_3h`). Missing fields may be `None`.

    Returns:
        Dictionary with `predicted_pm25`, `forecast_timestamp`, `model_version`,
        and `status`.
    """
    ts = _parse_timestamp(input_data.get("timestamp"))
    forecast_ts = (ts + timedelta(hours=1)).strftime(TIMESTAMP_FMT)

    pipeline, model_version = _load_model_and_version()
    if pipeline is None:
        pm25_val = _to_float_or_nan(input_data.get("pm25"))
        fallback_pred = round(max(0.0, pm25_val), 2) if not np.isnan(pm25_val) else 0.0
        return {
            "predicted_pm25": fallback_pred,
            "forecast_timestamp": forecast_ts,
            "model_version": model_version,
            "status": f"fallback: model file missing at {MODEL_PATH}",
        }

    features_df = _build_feature_frame(input_data, ts)
    try:
        raw_pred = float(pipeline.predict(features_df)[0])
        predicted_pm25 = round(max(0.0, raw_pred), 2)
        return {
            "predicted_pm25": predicted_pm25,
            "forecast_timestamp": forecast_ts,
            "model_version": model_version,
            "status": "ok",
        }
    except Exception as exc:  # pragma: no cover - defensive runtime fallback
        pm25_val = _to_float_or_nan(input_data.get("pm25"))
        fallback_pred = round(max(0.0, pm25_val), 2) if not np.isnan(pm25_val) else 0.0
        return {
            "predicted_pm25": fallback_pred,
            "forecast_timestamp": forecast_ts,
            "model_version": "persistence-fallback",
            "status": f"fallback: inference error ({exc})",
        }


if __name__ == "__main__":
    full_sample = {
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
    partial_sample = {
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

    print("Sample 1 (full features):", predict_next_hour(full_sample))
    print("Sample 2 (missing weather & lags):", predict_next_hour(partial_sample))
