"""Point metrics, per-entity breakdowns and the block bootstrap over days."""

import numpy as np
import pandas as pd


def mae(y, prediction) -> float:
    return float(np.mean(np.abs(np.asarray(y) - np.asarray(prediction))))


def rmse(y, prediction) -> float:
    return float(np.sqrt(np.mean((np.asarray(y) - np.asarray(prediction)) ** 2)))


def skill(model_mae: float, reference_mae: float) -> float:
    """1 - MAE_model / MAE_reference; positive means better than the reference."""

    if reference_mae <= 0:
        return float("nan")

    return float(1.0 - model_mae / reference_mae)


def mean_absolute_errors(y, predictions) -> np.ndarray:
    """Per-row absolute error, averaged over the seed runs given as a list of predictions."""

    y = np.asarray(y, dtype=float)

    return np.mean([np.abs(y - np.asarray(p, dtype=float)) for p in predictions], axis=0)


def per_entity_table(entity_names, abs_error, abs_error_reference) -> pd.DataFrame:
    frame = pd.DataFrame({
        "entity": np.asarray(entity_names),
        "model": np.asarray(abs_error),
        "reference": np.asarray(abs_error_reference),
    })

    table = frame.groupby("entity").agg(rows=("model", "size"), mae=("model", "mean"), reference_mae=("reference", "mean"))
    table["skill"] = [skill(m, r) for m, r in zip(table["mae"], table["reference_mae"])]

    return table


def share_better(table: pd.DataFrame) -> float:
    """Share of entities where the model has a lower MAE than the reference."""

    return float((table["mae"] < table["reference_mae"]).mean())


def block_bootstrap_mae_difference(abs_error_a, abs_error_b, blocks, n_boot: int = 2000, seed: int = 0):
    """
    MAE(a) - MAE(b) with a 95 % interval. Whole blocks (calendar days, all entities of that
    day together) are resampled with replacement, which keeps the dependence inside a day and
    between entities intact. Negative means a is better.
    """

    difference = np.asarray(abs_error_a, dtype=float) - np.asarray(abs_error_b, dtype=float)
    _, block_index = np.unique(np.asarray(blocks), return_inverse=True)
    n_blocks = int(block_index.max()) + 1

    block_sum = np.bincount(block_index, weights=difference, minlength=n_blocks)
    block_rows = np.bincount(block_index, minlength=n_blocks).astype(float)

    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n_blocks, size=(n_boot, n_blocks))
    resampled = block_sum[draws].sum(axis=1) / block_rows[draws].sum(axis=1)

    low, high = np.percentile(resampled, [2.5, 97.5])

    return {
        "difference": float(difference.mean()),
        "low": float(low),
        "high": float(high),
        "blocks": n_blocks,
    }


def excludes_zero(interval: dict) -> bool:
    return interval["high"] < 0 or interval["low"] > 0
