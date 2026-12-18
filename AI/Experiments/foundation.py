"""
Zero-shot pretrained forecasters: Chronos-Bolt and Chronos-2 (Amazon, `chronos-forecasting`).

Nothing is trained or fitted on our data. For a target row the model is given the raw values
of the same household / junction up to the forecast origin and its median forecast for the
target step is the prediction. The only choices (model size, context length) are made on a
seeded sample of validation rows.
"""

import os
import time

import numpy as np
import torch

from AI.Experiments.data import seen_mask
from AI.Experiments.timing import median_latency_ms

# transformers would otherwise try to import an installed TensorFlow it does not need.
os.environ.setdefault("USE_TF", "0")

MODEL_IDS = {
    "bolt-small": "amazon/chronos-bolt-small",
    "bolt-base": "amazon/chronos-bolt-base",
    "chronos-2": "amazon/chronos-2",
}
VAL_SAMPLE = 20_000
SAMPLE_SEED = 0
BATCH_SIZE = 256


def context_lengths(task, horizon: int) -> dict:
    """One week, or everything the protocol guarantees behind a row (two weeks)."""

    return {"1w": task.steps_per_week, "2w": task.history - horizon + 1}


def bolt_variants(task_name: str, horizon: int = 1) -> dict:
    from AI.Experiments.protocol import TASKS

    return {
        f"{size}/{name}": {"model": size, "context": length}
        for size in ("bolt-small", "bolt-base")
        for name, length in context_lengths(TASKS[task_name], horizon).items()
    }


def chronos2_variants(task_name: str, horizon: int = 1) -> dict:
    from AI.Experiments.protocol import TASKS

    return {
        f"chronos-2/{name}": {"model": "chronos-2", "context": length}
        for name, length in context_lengths(TASKS[task_name], horizon).items()
    }


def context_windows(panel, target_rows: np.ndarray, length: int, horizon: int) -> np.ndarray:
    """(rows, length) raw values ending at the forecast origin, `horizon` steps before each target."""

    if length + horizon - 1 > panel.task.history:
        raise ValueError("The context reaches further back than the guaranteed history")

    offsets = np.arange(-length + 1, 1)

    return panel.filled[(target_rows - horizon)[:, None] + offsets[None, :]].astype(np.float32)


def validation_sample(panel, rows, size: int = VAL_SAMPLE, seed: int = SAMPLE_SEED) -> np.ndarray:
    """Positions inside rows.val (seen entities only) that the choices are made on."""

    candidates = np.flatnonzero(seen_mask(panel, rows.val, rows.seen_entities))

    if len(candidates) <= size:
        return candidates

    return np.sort(np.random.default_rng(seed).choice(candidates, size=size, replace=False))


class MedianForecaster:
    """Wraps a Chronos pipeline: windows in, median forecast of the last requested step out."""

    def __init__(self, model: str, device: str, checkpoint=None):
        """`checkpoint`: a local directory with fine-tuned Chronos-2 weights, instead of the hub weights."""

        from chronos import BaseChronosPipeline, Chronos2Pipeline

        self.is_chronos2 = model == "chronos-2"

        if checkpoint is None:
            self.pipeline = BaseChronosPipeline.from_pretrained(MODEL_IDS[model], device_map=device)
        else:
            # Only the Chronos-2 loader reads a LoRA adapter directory (and merges the adapter).
            self.pipeline = Chronos2Pipeline.from_pretrained(str(checkpoint), device_map=device)

    def parameters(self) -> int:
        return int(sum(p.numel() for p in self.pipeline.model.parameters()))

    def to(self, device: str) -> "MedianForecaster":
        self.pipeline.model.to(device)

        return self

    @torch.no_grad()
    def forecast(self, windows: np.ndarray, horizon: int) -> np.ndarray:
        inputs = torch.from_numpy(windows)

        if self.is_chronos2:
            # cross_learning stays off: the rows of a batch are consecutive targets of one series,
            # and sharing information between them would show a row the values it has to predict.
            quantiles, _ = self.pipeline.predict_quantiles(
                inputs[:, None, :], prediction_length=horizon, quantile_levels=[0.5], batch_size=len(inputs),
                cross_learning=False)
            median = torch.stack([q[0, -1, 0] for q in quantiles])
        else:
            quantiles, _ = self.pipeline.predict_quantiles(inputs, prediction_length=horizon, quantile_levels=[0.5])
            median = quantiles[:, -1, 0]

        return median.float().cpu().numpy().astype(float)

    def forecast_rows(self, panel, target_rows, length: int, horizon: int, batch_size: int = BATCH_SIZE) -> np.ndarray:
        out = np.empty(len(target_rows))

        for start in range(0, len(target_rows), batch_size):
            chunk = target_rows[start:start + batch_size]
            out[start:start + batch_size] = self.forecast(context_windows(panel, chunk, length, horizon), horizon)

        return np.maximum(out, 0.0)


def predict_and_time(forecaster, context, length: int, splits) -> dict:
    """
    Predictions of a ready forecaster plus its inference cost. The validation split is only
    predicted on its seeded sample; every test row is predicted.
    """

    panel, rows, horizon = context.panel, context.rows, context.horizon
    predictions, predicted, started = {}, 0, time.perf_counter()

    for split in splits:
        target_rows = rows.of(split)
        chosen = validation_sample(panel, rows) if split == "val" else np.arange(len(target_rows))

        predictions[split] = np.full(len(target_rows), np.nan)
        predictions[split][chosen] = forecaster.forecast_rows(panel, target_rows[chosen], length, horizon)
        predicted += len(chosen)

    batch_us = (time.perf_counter() - started) / max(predicted, 1) * 1e6

    one = context_windows(panel, rows.val[:1], length, horizon)
    device_latency = median_latency_ms(lambda: forecaster.forecast(one, horizon), repeats=20, warmup=2)
    cpu_latency = device_latency

    if context.device != "cpu":
        forecaster.to("cpu")
        threads = torch.get_num_threads()
        torch.set_num_threads(1)

        try:
            cpu_latency = median_latency_ms(lambda: forecaster.forecast(one, horizon), repeats=10, warmup=1)
        finally:
            torch.set_num_threads(threads)

    return {
        "predictions": predictions,
        "parameters": forecaster.parameters(),
        "latency_ms": cpu_latency,
        "batch_us_per_prediction": batch_us,
        "notes": {
            "device": context.device,
            "latency_ms_on_device": device_latency,
            "validation_rows_scored": int(len(validation_sample(panel, rows))),
        },
    }


def fit_predict(context, config, seed, splits=("val",)):
    """Zero-shot: nothing is fitted, the hub weights predict as they are."""

    length = config["context"]
    out = predict_and_time(MedianForecaster(config["model"], context.device), context, length, splits)

    out["seconds"] = 0.0
    out["size"] = f"{out['parameters']:,} parameters (pretrained), {length}-step context"
    out["notes"]["model_id"] = MODEL_IDS[config["model"]]

    return out
