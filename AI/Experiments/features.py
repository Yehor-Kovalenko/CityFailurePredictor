"""
Tabular features for the boosted-tree candidates and the baselines.

Every feature of a row reads only values strictly before the row's forecast origin and only
from the row's own entity. With horizon h the origin is h steps before the target, so the
newest value a row may read is x[p - h].
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from AI.Experiments.data import Panel

TARGET_MODES = ("absolute", "change", "scaled_change")


def lag(values: np.ndarray, position: np.ndarray, steps: int) -> np.ndarray:
    """values shifted by `steps` inside each entity; NaN where the entity has no such past."""

    if steps < 1:
        raise ValueError("A lag must look at least one step back")

    out = np.full(len(values), np.nan)
    out[steps:] = values[:-steps]
    out[position < steps] = np.nan

    return out


def trailing_mean(values: np.ndarray, position: np.ndarray, window: int, gap: int = 1) -> np.ndarray:
    """Mean of the `window` values ending `gap` steps before each row (gap >= 1: target excluded)."""

    if gap < 1:
        raise ValueError("gap must be >= 1, otherwise the mean would include the target")

    missing = np.isnan(values)
    total = np.concatenate([[0.0], np.cumsum(np.where(missing, 0.0, values))])
    holes = np.concatenate([[0], np.cumsum(missing)])

    index = np.arange(len(values))
    end = index - gap + 1
    start = end - window
    valid = position >= window + gap - 1

    end, start = np.where(valid, end, 0), np.where(valid, start, 0)
    out = (total[end] - total[start]) / window
    out[~valid | (holes[end] - holes[start] > 0)] = np.nan

    return out


def trailing_level(panel: Panel, horizon: int = 1) -> np.ndarray:
    """Mean of the last week known at the forecast origin, floored so it can be divided by."""

    level = trailing_mean(panel.filled, panel.position, panel.task.steps_per_week, gap=horizon)

    return np.maximum(level, panel.task.level_floor)


def last_known(panel: Panel, horizon: int = 1) -> np.ndarray:
    """The persistence forecast: the newest value known at the forecast origin."""

    return lag(panel.filled, panel.position, horizon)


def seasonal_naive(panel: Panel, horizon: int = 1) -> np.ndarray:
    season = panel.task.seasonal_naive_lag

    if season < horizon:
        raise ValueError("The seasonal lag is not known yet at this horizon")

    return lag(panel.filled, panel.position, season)


@dataclass(frozen=True)
class TabularSpec:
    """
    recent_lags are counted from the forecast origin (1 = newest known value);
    seasonal_lags are counted from the target and must be >= the horizon.
    """

    recent_lags: tuple
    seasonal_lags: tuple = ()
    rolling_windows: tuple = ()
    calendar: tuple = ("slot", "dayofweek")
    target: str = "absolute"
    entity_code: bool = False

    def __post_init__(self):
        if self.target not in TARGET_MODES:
            raise ValueError(f"Unknown target mode {self.target!r}")


def calendar_features(timestamps, steps_per_day: int) -> dict:
    stamps = pd.DatetimeIndex(timestamps)
    minutes_per_step = 24 * 60 // steps_per_day

    return {
        "slot": (stamps.hour * 60 + stamps.minute) // minutes_per_step,
        "hour": stamps.hour,
        "dayofweek": stamps.dayofweek,
        "month": stamps.month,
        "dayofyear": stamps.dayofyear,
    }


def tabular_features(panel: Panel, spec: TabularSpec, horizon: int = 1):
    """Feature matrix for every panel row (callers pick their rows) and the column names."""

    values, position = panel.filled, panel.position
    scale = trailing_level(panel, horizon) if spec.target == "scaled_change" else 1.0

    columns, names = [], []

    for k in spec.recent_lags:
        columns.append(lag(values, position, horizon - 1 + k) / scale)
        names.append(f"lag_{k}")

    for k in spec.seasonal_lags:
        if k < horizon:
            raise ValueError(f"Seasonal lag {k} is not known at horizon {horizon}")

        columns.append(lag(values, position, k) / scale)
        names.append(f"seasonal_lag_{k}")

    for window in spec.rolling_windows:
        columns.append(trailing_mean(values, position, window, gap=horizon) / scale)
        names.append(f"mean_{window}")

    calendar = calendar_features(panel.timestamp, panel.task.steps_per_day)

    for name in spec.calendar:
        columns.append(np.asarray(calendar[name], dtype=float))
        names.append(name)

    if spec.entity_code:
        columns.append(panel.entity.astype(float))
        names.append("entity_code")

    return np.column_stack(columns).astype(np.float32), names


def encode_target(y, last, level, mode: str) -> np.ndarray:
    if mode == "absolute":
        return np.asarray(y, dtype=float)

    if mode == "change":
        return y - last

    return (y - last) / level


def decode_prediction(prediction, last, level, mode: str) -> np.ndarray:
    """Back to original units; consumption and vehicle counts cannot be negative."""

    if mode == "absolute":
        out = np.asarray(prediction, dtype=float)
    elif mode == "change":
        out = last + prediction
    else:
        out = last + prediction * level

    return np.maximum(out, 0.0)
