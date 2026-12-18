"""Shared pieces of the neural candidates: seeding, window batches and the training loop."""

import copy
import random
import time

import numpy as np
import pandas as pd
import torch

from AI.Experiments.data import Panel, Rows, seen_mask
from AI.Experiments.features import trailing_level
from AI.Experiments.timing import median_latency_ms

CHANNEL_GROUPS = ("value", "daily", "weekly", "clock")
CLOCK_CHANNELS = 4

CHANNEL_SETS = {
    "value": ("value",),
    "value+clock": ("value", "clock"),
    "value+clock+seasonal": ("value", "daily", "weekly", "clock"),
}

# Window lengths per task: about a day or two, and a full week.
LOOKBACKS = {
    "electricity": {"short": 96, "week": 336},
    "traffic": {"short": 48, "week": 168},
}

# Wall-clock cap of one training run; early stopping usually ends it sooner.
TIME_BUDGET_S = {"electricity": 120.0, "traffic": 90.0}


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False


def default_device() -> str:
    return "cuda" if torch.cuda.is_available() else "cpu"


def clock_matrix(timestamps, steps_per_day: int) -> np.ndarray:
    """sin/cos of the time of day and of the day of week, one row per timestamp."""

    stamps = pd.DatetimeIndex(timestamps)
    day_phase = 2 * np.pi * (stamps.hour * 60 + stamps.minute) / (24 * 60)
    week_phase = 2 * np.pi * (stamps.dayofweek * 24 * 60 + stamps.hour * 60 + stamps.minute) / (7 * 24 * 60)

    return np.column_stack([np.sin(day_phase), np.cos(day_phase), np.sin(week_phase), np.cos(week_phase)])


def n_channels(channels) -> int:
    return sum(CLOCK_CHANNELS if name == "clock" else 1 for name in channels)


class WindowSource:
    """
    Builds model inputs for target rows straight from the panel tensors.

    For a target at row p and horizon h the window covers rows p-h-lookback+1 .. p-h. All
    channels are divided by the trailing level known at the origin, so nothing in a batch
    depends on the target or on anything after the origin:
      value   x[i]
      daily   x[i + h - day]   (the value one day before the step being predicted from i)
      weekly  x[i + h - week]
      clock   sin/cos clock of row i + h
    """

    def __init__(self, panel: Panel, horizon: int = 1, device: str = "cpu"):
        if horizon > panel.task.steps_per_day:
            raise ValueError("Horizons beyond one day are not supported by the seasonal channels")

        self.panel = panel
        self.horizon = horizon
        self.device = device

        as_tensor = lambda a: torch.as_tensor(np.asarray(a), dtype=torch.float32, device=device)  # noqa: E731

        self.filled = as_tensor(np.nan_to_num(panel.filled, nan=0.0))
        self.observed = as_tensor(np.nan_to_num(panel.observed, nan=0.0))
        self.level = as_tensor(np.nan_to_num(trailing_level(panel, horizon), nan=1.0))
        self.clock = as_tensor(clock_matrix(panel.timestamp, panel.task.steps_per_day))

    def check_lookback(self, lookback: int) -> None:
        if lookback + self.panel.task.steps_per_week - 1 > self.panel.task.history:
            raise ValueError("The lookback reaches further back than the guaranteed history")

    def window_index(self, p: torch.Tensor, lookback: int) -> torch.Tensor:
        offsets = torch.arange(-lookback + 1, 1, device=self.device)

        return (p - self.horizon)[:, None] + offsets[None, :]

    def inputs(self, p: torch.Tensor, lookback: int, channels) -> torch.Tensor:
        """(batch, channels, lookback) for target rows p."""

        task, h = self.panel.task, self.horizon
        index = self.window_index(p, lookback)
        level = self.level[p][:, None]

        parts = []

        for name in channels:
            if name == "value":
                parts.append((self.filled[index] / level)[:, None, :])
            elif name == "daily":
                parts.append((self.filled[index + h - task.steps_per_day] / level)[:, None, :])
            elif name == "weekly":
                parts.append((self.filled[index + h - task.steps_per_week] / level)[:, None, :])
            elif name == "clock":
                parts.append(self.clock[index + h].permute(0, 2, 1))
            else:
                raise ValueError(f"Unknown channel group {name!r}")

        return torch.cat(parts, dim=1)

    def last(self, p: torch.Tensor) -> torch.Tensor:
        return self.filled[p - self.horizon]


class SingleSeriesProblem:
    """One sample per (entity, target time); the model sees that entity's own channels only."""

    def __init__(self, source: WindowSource, rows: Rows, lookback: int, channels):
        source.check_lookback(lookback)

        self.source, self.rows, self.lookback, self.channels = source, rows, lookback, tuple(channels)
        self.input_channels = n_channels(channels)
        self.n_targets = 1

        to_device = lambda a: torch.as_tensor(a, dtype=torch.long, device=source.device)  # noqa: E731
        panel = source.panel

        self.train_rows = to_device(rows.train)
        self.split_rows = {split: to_device(rows.of(split)) for split in ("val", "test")}
        self.selection_mask = seen_mask(panel, rows.val, rows.seen_entities)

    def n_train(self) -> int:
        return len(self.train_rows)

    def batch(self, p: torch.Tensor):
        """inputs, scaled target, level."""

        source = self.source
        level = source.level[p]
        target = (source.observed[p] - source.last(p)) / level

        return source.inputs(p, self.lookback, self.channels), target[:, None], level[:, None]

    def train_batch(self, sample: torch.Tensor):
        return self.batch(self.train_rows[sample])

    @torch.no_grad()
    def predict(self, model, split: str, batch_size=None) -> np.ndarray:
        """Predictions in original units, aligned with rows.of(split)."""

        # About 350k window steps per batch keep the recurrent model inside a 6 GB card.
        batch_size = batch_size or max(256, 350_000 // self.lookback)

        model.eval()
        source, p_all, out = self.source, self.split_rows[split], []

        for start in range(0, len(p_all), batch_size):
            p = p_all[start:start + batch_size]
            scaled = model(source.inputs(p, self.lookback, self.channels))[:, 0]
            out.append(torch.clamp(source.last(p) + scaled * source.level[p], min=0.0))

        return torch.cat(out).cpu().numpy().astype(float)

    def selection_mae(self, model) -> float:
        """Validation MAE in original units over seen entities: the only signal used for choices."""

        truth = self.source.panel.observed[self.rows.val]
        error = np.abs(self.predict(model, "val") - truth)

        return float(error[self.selection_mask].mean())


def count_parameters(model) -> int:
    return int(sum(p.numel() for p in model.parameters() if p.requires_grad))


def train_model(
    model,
    problem,
    seed: int,
    loss_units: str = "original",
    lr: float = 1e-3,
    batch_size: int = 512,
    steps_per_round: int = 400,
    max_rounds: int = 60,
    patience: int = 8,
    time_budget_s: float = 300.0,
):
    """
    AdamW on an L1 loss with early stopping on the validation MAE of seen entities.
    loss_units 'scaled' weighs every series equally, 'original' weighs errors in real units
    (the reported metric). Returns the best model state's history.
    """

    seed_everything(seed)

    device = problem.source.device
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, factor=0.5, patience=max(patience // 3, 1))
    generator = torch.Generator(device="cpu").manual_seed(seed)

    n_train = problem.n_train()
    steps = min(steps_per_round, max(n_train // batch_size, 1))
    order, cursor = torch.randperm(n_train, generator=generator), 0

    best_mae, best_state, stale, history = float("inf"), None, 0, []
    stopped_by = "round limit"
    started = time.perf_counter()

    for round_number in range(max_rounds):
        model.train()

        for _ in range(steps):
            if cursor + batch_size > n_train:
                order, cursor = torch.randperm(n_train, generator=generator), 0

            sample = order[cursor:cursor + batch_size].to(device)
            cursor += batch_size

            x, target, level = problem.train_batch(sample)
            error = (model(x) - target).abs()

            if loss_units == "original":
                error = error * level

            loss = error.mean()
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()

        val_mae = problem.selection_mae(model)
        history.append(val_mae)
        scheduler.step(val_mae)

        if val_mae < best_mae:
            best_mae, stale = val_mae, 0
            best_state = copy.deepcopy(model.state_dict())
        else:
            stale += 1

        if stale >= patience:
            stopped_by = "early stopping"
            break

        if time.perf_counter() - started > time_budget_s:
            stopped_by = "time budget"
            break

    model.load_state_dict(best_state)

    return {
        "seconds": time.perf_counter() - started,
        "rounds": len(history),
        "stopped_by": stopped_by,
        "steps_per_round": steps,
        "best_val_mae": best_mae,
        "parameters": count_parameters(model),
    }


def window_grid(task_name: str, channel_sets=("value", "value+clock+seasonal")) -> dict:
    """Window length x input channels: the selection grid shared by the window models."""

    return {
        f"{length}/{channels}": {"lookback": lookback, "channels": channels}
        for length, lookback in LOOKBACKS[task_name].items()
        for channels in channel_sets
    }


def fit_predict_windows(context, build_model, config: dict, seed: int, splits=("val",), **train_args):
    """
    Trains one single-series window model and returns the pieces the runner stores.
    build_model(input_channels, lookback) -> nn.Module mapping (batch, channels, lookback)
    to (batch, 1): the change from the last known value, in units of the trailing level.
    """

    source = context.window_source()
    task_name = context.panel.task.name
    problem = SingleSeriesProblem(source, context.rows, config["lookback"], CHANNEL_SETS[config["channels"]])

    seed_everything(seed)
    model = build_model(problem.input_channels, config["lookback"]).to(source.device)

    train_args.setdefault("time_budget_s", TIME_BUDGET_S.get(task_name, 60.0))
    info = train_model(model, problem, seed, loss_units=config.get("loss_units", "original"), **train_args)

    started = time.perf_counter()
    predictions = {split: problem.predict(model, split) for split in splits}
    predicted = sum(len(p) for p in predictions.values())
    batch_us = (time.perf_counter() - started) / max(predicted, 1) * 1e6

    return {
        "predictions": predictions,
        "seconds": info["seconds"],
        "size": f"{info['parameters']:,} parameters, {config['lookback']}-step window",
        "parameters": info["parameters"],
        "latency_ms": cpu_latency_ms(model, problem),
        "batch_us_per_prediction": batch_us,
        "notes": {key: info[key] for key in ("rounds", "steps_per_round", "best_val_mae", "stopped_by")},
    }


@torch.no_grad()
def cpu_latency_ms(model, problem) -> float:
    """One window through a CPU copy of the model: what a service without a GPU pays per reading."""

    cpu_model = copy.deepcopy(model).to("cpu").eval()
    x = problem.source.inputs(problem.split_rows["val"][:1], problem.lookback, problem.channels).to("cpu")

    threads = torch.get_num_threads()
    torch.set_num_threads(1)

    try:
        return median_latency_ms(lambda: cpu_model(x))
    finally:
        torch.set_num_threads(threads)
