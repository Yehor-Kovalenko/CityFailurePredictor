"""Fixed evaluation protocol: tasks, split dates and split labels."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

SPLITS = ("train", "val", "test")


@dataclass(frozen=True)
class Task:
    name: str
    freq: str
    steps_per_day: int
    steps_per_week: int
    seasonal_naive_lag: int
    level_floor: float
    train_end: str
    val_end: str
    test_end: str

    @property
    def history(self) -> int:
        """Grid slots every scored row must have behind it (the same rows for every model)."""
        return 2 * self.steps_per_week


# Boundaries are half-open: train < train_end <= val < val_end <= test < test_end.
ELECTRICITY = Task(
    name="electricity",
    freq="30min",
    steps_per_day=48,
    steps_per_week=336,
    seasonal_naive_lag=48,
    level_floor=0.02,
    train_end="2013-06-01",
    val_end="2013-10-01",
    test_end="2014-03-01",
)

TRAFFIC = Task(
    name="traffic",
    freq="1h",
    steps_per_day=24,
    steps_per_week=168,
    seasonal_naive_lag=168,
    level_floor=1.0,
    train_end="2017-01-01",
    val_end="2017-06-01",
    test_end="2017-07-01",
)

TASKS = {task.name: task for task in (ELECTRICITY, TRAFFIC)}


def split_labels(timestamps, task: Task) -> np.ndarray:
    """Split name of every target timestamp; '' for timestamps after the test window."""

    timestamps = pd.DatetimeIndex(timestamps)
    train_end, val_end, test_end = (pd.Timestamp(d) for d in (task.train_end, task.val_end, task.test_end))

    labels = np.full(len(timestamps), "", dtype=object)
    labels[timestamps < train_end] = "train"
    labels[(timestamps >= train_end) & (timestamps < val_end)] = "val"
    labels[(timestamps >= val_end) & (timestamps < test_end)] = "test"

    return labels
