"""Loading the raw CSV files into one regular-grid panel per task."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from AI.Experiments.protocol import ELECTRICITY, TRAFFIC, Task, split_labels

ELECTRICITY_VALUE_COLUMN = "KWH/hh (per half hour)"

# Inputs are forward-filled over short gaps (trailing information only); targets never are.
FILL_LIMIT_STEPS = 48


@dataclass(frozen=True)
class Panel:
    """All series of a task, concatenated entity after entity on a regular time grid."""

    task: Task
    entities: tuple
    entity: np.ndarray
    position: np.ndarray
    timestamp: np.ndarray
    observed: np.ndarray
    filled: np.ndarray

    def __len__(self) -> int:
        return len(self.entity)

    def entity_names(self, rows) -> np.ndarray:
        return np.asarray(self.entities, dtype=object)[self.entity[rows]]


def build_panel(frame: pd.DataFrame, task: Task, fill_limit: int = FILL_LIMIT_STEPS) -> Panel:
    """frame: columns entity, timestamp, value. Off-grid and duplicated timestamps are dropped."""

    frame = frame.dropna(subset=["timestamp"])
    on_grid = frame["timestamp"] == frame["timestamp"].dt.floor(task.freq)
    frame = frame[on_grid].drop_duplicates(["entity", "timestamp"], keep="first")

    entities, codes, positions, timestamps, observed, filled = [], [], [], [], [], []

    for code, (name, group) in enumerate(frame.groupby("entity", sort=True)):
        series = group.set_index("timestamp")["value"].sort_index().asfreq(task.freq)

        entities.append(str(name))
        codes.append(np.full(len(series), code, dtype=np.int64))
        positions.append(np.arange(len(series), dtype=np.int64))
        timestamps.append(series.index.to_numpy())
        observed.append(series.to_numpy(dtype=float))
        filled.append(series.ffill(limit=fill_limit).to_numpy(dtype=float))

    return Panel(
        task=task,
        entities=tuple(entities),
        entity=np.concatenate(codes),
        position=np.concatenate(positions),
        timestamp=np.concatenate(timestamps),
        observed=np.concatenate(observed),
        filled=np.concatenate(filled),
    )


def load_electricity(paths) -> Panel:
    """paths: one or more Low Carbon London CSV partitions."""

    if isinstance(paths, str):
        paths = [paths]

    frames = []

    for path in paths:
        raw = pd.read_csv(path)
        raw.columns = raw.columns.str.strip()

        frames.append(pd.DataFrame({
            "entity": raw["LCLid"].astype(str).str.strip(),
            "timestamp": pd.to_datetime(raw["DateTime"], errors="coerce"),
            "value": pd.to_numeric(raw[ELECTRICITY_VALUE_COLUMN], errors="coerce"),
        }))

    return build_panel(pd.concat(frames, ignore_index=True), ELECTRICITY)


def load_traffic(path) -> Panel:
    raw = pd.read_csv(path)

    frame = pd.DataFrame({
        "entity": raw["Junction"].astype(int).astype(str),
        "timestamp": pd.to_datetime(raw["DateTime"], errors="coerce"),
        "value": raw["Vehicles"].astype(float),
    })

    return build_panel(frame, TRAFFIC)


def history_complete(panel: Panel, need: int) -> np.ndarray:
    """True where the `need` grid slots before a row belong to the same entity and hold a value."""

    missing = np.concatenate([[0], np.cumsum(np.isnan(panel.filled))])
    index = np.arange(len(panel))
    start = np.maximum(index - need, 0)

    return (panel.position >= need) & (missing[index] - missing[start] == 0)


@dataclass(frozen=True)
class Rows:
    """Row numbers (into the panel) every model is trained and scored on, per split."""

    train: np.ndarray
    val: np.ndarray
    test: np.ndarray
    seen_entities: tuple
    unseen_entities: tuple

    def of(self, split: str) -> np.ndarray:
        return getattr(self, split)


def evaluation_rows(panel: Panel) -> Rows:
    """
    A row is usable when its target was really observed and it has a complete history behind
    it. Entities without any training row are "unseen": they are scored, never fitted or
    used for model selection.
    """

    usable = ~np.isnan(panel.observed) & history_complete(panel, panel.task.history)
    labels = split_labels(panel.timestamp, panel.task)

    by_split = {split: np.flatnonzero(usable & (labels == split)) for split in ("train", "val", "test")}

    seen_codes = set(np.unique(panel.entity[by_split["train"]]).tolist())
    seen = tuple(name for code, name in enumerate(panel.entities) if code in seen_codes)
    unseen = tuple(name for code, name in enumerate(panel.entities) if code not in seen_codes)

    return Rows(seen_entities=seen, unseen_entities=unseen, **by_split)


def seen_mask(panel: Panel, rows: np.ndarray, seen_entities) -> np.ndarray:
    seen = set(seen_entities)

    return np.array([name in seen for name in panel.entities], dtype=bool)[panel.entity[rows]]
