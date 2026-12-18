"""Boosted-tree candidates and the shipped models (committed weights and a protocol retrain)."""

import json
import time
from pathlib import Path

import numpy as np
from xgboost import XGBRegressor
from xgboost.callback import TrainingCallback

from AI.Experiments import MAX_THREADS
from AI.Experiments.data import Panel, Rows, seen_mask
from AI.Experiments.features import (
    TARGET_MODES,
    TabularSpec,
    decode_prediction,
    encode_target,
    last_known,
    tabular_features,
    trailing_level,
)
from AI.Experiments.timing import median_latency_ms

REPO_ROOT = Path(__file__).resolve().parents[2]
RESOURCES = REPO_ROOT / "AI" / "Domain" / "Resources"

# What the service ships: raw lags only for electricity; lags, calendar and junction code for traffic.
SHIPPED_SPECS = {
    "electricity": TabularSpec(recent_lags=tuple(range(24, 0, -1)), calendar=()),
    "traffic": TabularSpec(
        recent_lags=tuple(range(6, 0, -1)),
        calendar=("hour", "dayofweek", "month", "dayofyear"),
        entity_code=True,
    ),
}
SHIPPED_TRAIN_ENTITIES = {"electricity": ("MAC000002",), "traffic": None}

RICH_FEATURES = {
    "electricity": {"recent_lags": tuple(range(1, 25)), "seasonal_lags": (47, 48, 49, 336), "rolling_windows": (48, 336)},
    "traffic": {"recent_lags": tuple(range(1, 25)), "seasonal_lags": (48, 168), "rolling_windows": (24, 168)},
}

OBJECTIVES = {"squared": "reg:squarederror", "absolute": "reg:absoluteerror"}

# Wall-clock cap of one fit; early stopping on the validation split usually ends it sooner.
TIME_BUDGET_S = 240.0


class TimeBudget(TrainingCallback):
    """Stops boosting once the budget is spent; the best validation round so far is kept."""

    def __init__(self, seconds: float):
        super().__init__()
        self.seconds = seconds
        self.started = None
        self.spent = False

    def after_iteration(self, model, epoch, evals_log) -> bool:
        if self.started is None:
            self.started = time.perf_counter()

        self.spent = time.perf_counter() - self.started > self.seconds

        return self.spent


def rich_spec(task_name: str, target: str, horizon: int = 1) -> TabularSpec:
    features = RICH_FEATURES[task_name]

    return TabularSpec(
        recent_lags=features["recent_lags"],
        seasonal_lags=tuple(k for k in features["seasonal_lags"] if k >= horizon),
        rolling_windows=features["rolling_windows"],
        calendar=("slot", "dayofweek"),
        target=target,
    )


def _original_unit_weights(level, target: str, objective: str):
    """Makes the scaled target minimise the error in original units, like the other targets."""

    if target != "scaled_change":
        return None

    return level if objective == "absolute" else level ** 2


def fit_predict_boosted(
    panel: Panel,
    rows: Rows,
    spec: TabularSpec,
    objective: str = "squared",
    seed: int = 0,
    horizon: int = 1,
    splits=("val",),
    train_entities=None,
    early_stopping: bool = True,
    n_jobs: int = MAX_THREADS,
    device: str = "cpu",
    time_budget_s: float = TIME_BUDGET_S,
):
    """
    Trains on the training rows, stops on the validation rows of seen entities and returns
    predictions in original units for the requested splits.
    """

    X, names = tabular_features(panel, spec, horizon)
    last, level = last_known(panel, horizon), trailing_level(panel, horizon)
    target = encode_target(panel.observed, last, level, spec.target)
    weights = _original_unit_weights(level, spec.target, objective)

    train = rows.train
    if train_entities is not None:
        train = train[seen_mask(panel, train, train_entities)]

    val = rows.val[seen_mask(panel, rows.val, rows.seen_entities)]

    budget = TimeBudget(time_budget_s)
    model = XGBRegressor(
        n_estimators=3000 if early_stopping else 500,
        learning_rate=0.05,
        max_depth=6,
        subsample=0.8,
        colsample_bytree=0.8,
        objective=OBJECTIVES[objective],
        tree_method="hist",
        device=device,
        random_state=seed,
        n_jobs=n_jobs,
        early_stopping_rounds=50 if early_stopping else None,
        eval_metric="mae" if objective == "absolute" else "rmse",
        callbacks=[budget] if early_stopping else None,
    )

    started = time.perf_counter()
    fit_args = {"sample_weight": None if weights is None else weights[train]}

    if early_stopping:
        fit_args["eval_set"] = [(X[val], target[val])]
        fit_args["sample_weight_eval_set"] = None if weights is None else [weights[val]]
        fit_args["verbose"] = False

    model.fit(X[train], target[train], **fit_args)
    seconds = time.perf_counter() - started

    # Trained on the GPU when there is one, always used from the CPU like the service would.
    model.set_params(device="cpu")

    predictions = {
        split: decode_prediction(model.predict(X[rows.of(split)]), last[rows.of(split)], level[rows.of(split)], spec.target)
        for split in splits
    }

    # Without a recorded best round (no early stopping, or stopped before the first check) all trees count.
    best = getattr(model, "best_iteration", None)
    trees = model.get_booster().num_boosted_rounds() if best is None else int(best + 1)

    return {
        "predictions": predictions,
        "seconds": seconds,
        "size": f"{trees} trees, depth 6, {len(names)} features",
        "parameters": _node_count(model),
        "latency_ms": _single_row_latency(model, X[train[:1]]),
        "train_rows": int(len(train)),
        "notes": {"trained_on": device, "stopped_by": "time budget" if budget.spent else "early stopping or tree limit"},
    }


def _node_count(model) -> int:
    """Split and leaf nodes of the trees that are used for prediction."""

    used = getattr(model, "best_iteration", None)
    frame = model.get_booster().trees_to_dataframe()

    if used is not None:
        frame = frame[frame["Tree"] <= used]

    return int(len(frame))


def _single_row_latency(model, row) -> float:
    """One row at a time on one thread: how the service calls the model for every reading."""

    threads = model.get_params()["n_jobs"]
    model.set_params(n_jobs=1)

    try:
        return median_latency_ms(lambda: model.predict(row))
    finally:
        model.set_params(n_jobs=threads)


def predict_shipped(panel: Panel, rows: Rows, splits=("val",)):
    """Scores the weights committed in the repository exactly as the service would use them."""

    from AI.Domain.Models.xgboost_model import XGBoostModel

    task_name = panel.task.name

    with open(RESOURCES / "Configs" / task_name / "inference_config.json") as f:
        weights_path = RESOURCES / "ModelWeights" / json.load(f)["model"]["path"]

    model = XGBoostModel()
    model.load(str(weights_path))
    model.model.set_params(n_jobs=MAX_THREADS)

    X, names = tabular_features(panel, SHIPPED_SPECS[task_name])

    return {
        "predictions": {split: np.asarray(model.predict(X[rows.of(split)]), dtype=float) for split in splits},
        "seconds": 0.0,
        "size": f"{model.model.n_estimators} trees, depth {model.model.max_depth}, {len(names)} features",
        "parameters": _node_count(model.model),
        "latency_ms": _single_row_latency(model.model, X[rows.of(splits[0])[:1]]),
        "train_rows": None,
    }


def variants(task_name: str, horizon: int = 1) -> dict:
    """What the target is and which error the trees minimise; the features stay fixed."""

    return {
        f"{target}/{objective}": {"target": target, "objective": objective}
        for target in TARGET_MODES
        for objective in OBJECTIVES
    }


def fit_predict_rich(context, config, seed, splits=("val",)):
    spec = rich_spec(context.panel.task.name, config["target"], context.horizon)

    return fit_predict_boosted(
        context.panel,
        context.rows,
        spec,
        objective=config["objective"],
        seed=seed,
        horizon=context.horizon,
        splits=splits,
        device=context.device,
    )


def fit_predict_shipped(context, config, seed, splits=("val",)):
    return predict_shipped(context.panel, context.rows, splits)


def fit_predict_shipped_style(context, config, seed, splits=("val",)):
    """The shipped recipe (features, 500 trees, no early stopping) retrained on the protocol's training split."""

    task_name = context.panel.task.name

    return fit_predict_boosted(
        context.panel,
        context.rows,
        SHIPPED_SPECS[task_name],
        objective="squared",
        seed=seed,
        splits=splits,
        train_entities=SHIPPED_TRAIN_ENTITIES[task_name],
        early_stopping=False,
    )
