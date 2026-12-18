"""
Chronos-2 fine-tuned on the training split (`Chronos2Pipeline.fit`, LoRA adapters or all weights).

The model is trained on what every other candidate is trained on: the values of the entities
with training rows, strictly before the end of the training split. Learning rate and mode are
compared on the seeded validation sample of the zero-shot candidates; the fine-tuned model is
then scored through exactly the same code as zero-shot Chronos-2.

The fitted weights are kept under `runs/` (git-ignored) so that the model chosen on validation
is the one scored on the test split, without training it a second time.
"""

import gc
import hashlib
import importlib.machinery
import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import numpy as np

from AI.Experiments.protocol import TASKS

CHECKPOINT_ROOT = Path(__file__).resolve().parent / "runs" / "chronos2-finetuned"
CHECKPOINT_NAME = "finetuned-ckpt"
FIT_RECORD = "fit.json"

NUM_STEPS = 1000
# Series per update. The library default (256) does not fit a 6 GB card at a two-week context;
# with all weights trainable 64 does not fit either at the 672-step electricity context.
BATCH_SIZE = {"lora": 64, "full": 32}
LEARNING_RATES = {"lora/lr1e-5": ("lora", 1e-5), "lora/lr1e-4": ("lora", 1e-4), "full/lr1e-6": ("full", 1e-6)}


def variants(task_name: str, horizon: int = 1) -> dict:
    """
    LoRA at the rate the library recommends and at ten times that rate, and all weights at the
    library default. The context is the two weeks zero-shot Chronos-2 chose on validation.
    """

    context = TASKS[task_name].history - horizon + 1

    return {
        name: {"mode": mode, "learning_rate": rate, "steps": NUM_STEPS, "batch": BATCH_SIZE[mode], "context": context}
        for name, (mode, rate) in LEARNING_RATES.items()
    }


def training_series(panel, rows) -> list:
    """
    One array per entity with training rows: its recorded values before the end of the training
    split, gaps left as NaN (the model masks them in its input and in its loss).
    """

    train_end = np.datetime64(panel.task.train_end)
    before = panel.timestamp < train_end
    seen = set(rows.seen_entities)

    return [
        panel.observed[before & (panel.entity == code)].astype(np.float32)
        for code, name in enumerate(panel.entities) if name in seen
    ]


def fit_key(task_name: str, horizon: int, config: dict, seed: int, series: list) -> dict:
    """Everything a stored fit depends on; a stored fit is only reused when all of it matches."""

    return {
        "task": task_name,
        "horizon": int(horizon),
        "config": dict(sorted(config.items())),
        "seed": int(seed),
        "series": len(series),
        "values": int(sum(len(s) for s in series)),
        "checksum": round(float(sum(np.nansum(s, dtype=np.float64) for s in series)), 3),
    }


def fit_directory(key: dict) -> Path:
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:10]

    return CHECKPOINT_ROOT / f"{key['task']}-h{key['horizon']}-{key['config']['mode']}-seed{key['seed']}-{digest}"


def stored_fit(directory: Path, key: dict):
    """The record of an earlier, complete fit with the same key, or None."""

    path = directory / FIT_RECORD

    if not path.exists() or not (directory / CHECKPOINT_NAME).is_dir():
        return None

    record = json.loads(path.read_text())

    return record if record.get("key") == key else None


def hide_foreign_apex() -> None:
    """
    transformers.trainer imports NVIDIA Apex whenever some package called `apex` is installed
    and fails on import when that is the unrelated PyPI package of the same name. Apex is only
    used for fp16 with `half_precision_backend="apex"`, so an empty stand-in is enough.
    """

    try:
        import apex.amp  # noqa: F401
    except ImportError as error:
        if error.name == "apex":
            return

        stand_in = types.ModuleType("apex")
        stand_in.__spec__ = importlib.machinery.ModuleSpec("apex", loader=None)
        stand_in.amp = None
        sys.modules["apex"] = stand_in


def require_peft_for_lora(mode: str) -> None:
    """Without peft the library only warns and trains all weights, under the name of a LoRA variant."""

    if mode == "lora" and importlib.util.find_spec("peft") is None:
        raise RuntimeError("LoRA fine-tuning needs the peft package (see AI/requirements-experiments.txt)")


def fine_tune(context, config: dict, seed: int, series: list, directory: Path) -> dict:
    """Runs `Chronos2Pipeline.fit` and leaves the checkpoint in `directory`; returns the cost."""

    require_peft_for_lora(config["mode"])

    import torch
    import transformers

    from AI.Experiments import foundation

    hide_foreign_apex()

    from transformers.trainer_callback import TrainerCallback

    class LossLog(TrainerCallback):
        def __init__(self):
            self.rows = []

        def on_log(self, args, state, control, logs=None, **kwargs):
            if logs and "loss" in logs:
                self.rows.append([int(state.global_step), float(logs["loss"])])

    on_gpu = str(context.device).startswith("cuda")
    base = foundation.MedianForecaster("chronos-2", context.device)
    losses = LossLog()

    # Seeds the LoRA initialisation; the trainer seeds the sampling of the training windows.
    transformers.set_seed(seed)

    if on_gpu:
        torch.cuda.reset_peak_memory_stats()

    started = time.perf_counter()
    fitted = base.pipeline.fit(
        series,
        prediction_length=context.horizon,
        finetune_mode=config["mode"],
        context_length=config["context"],
        # Every training window has the full context behind it, like every scored row.
        min_past=config["context"],
        learning_rate=config["learning_rate"],
        num_steps=config["steps"],
        batch_size=config["batch"],
        output_dir=str(directory),
        finetuned_ckpt_name=CHECKPOINT_NAME,
        callbacks=[losses],
        remove_printer_callback=True,
        disable_tqdm=True,
        logging_steps=max(1, config["steps"] // 20),
        seed=seed,
    )
    seconds = time.perf_counter() - started

    record = {
        "seconds": seconds,
        "trainable_parameters": int(sum(p.numel() for p in fitted.model.parameters() if p.requires_grad)),
        "peak_gpu_mib": torch.cuda.max_memory_allocated() / 2 ** 20 if on_gpu else None,
        "peak_gpu_reserved_mib": torch.cuda.max_memory_reserved() / 2 ** 20 if on_gpu else None,
        "loss": losses.rows,
    }

    # The pipeline `fit` returns is not used for prediction: its model is left in training mode
    # (dropout on) and its forward stays wrapped in the trainer's bf16 autocast. The saved
    # checkpoint loads like the zero-shot model: evaluation mode, float32, adapters merged.
    del fitted, base
    gc.collect()

    if on_gpu:
        torch.cuda.empty_cache()

    return record


def fit_predict(context, config, seed, splits=("val",)):
    from AI.Experiments import foundation

    panel, rows = context.panel, context.rows
    series = training_series(panel, rows)
    key = fit_key(panel.task.name, context.horizon, config, seed, series)
    directory = fit_directory(key)
    record = stored_fit(directory, key)
    reused = record is not None

    if not reused:
        record = fine_tune(context, config, seed, series, directory)
        record["key"] = key
        (directory / FIT_RECORD).write_text(json.dumps(record, indent=2))

    forecaster = foundation.MedianForecaster("chronos-2", context.device, checkpoint=directory / CHECKPOINT_NAME)
    out = foundation.predict_and_time(forecaster, context, config["context"], splits)

    trained = "all weights" if config["mode"] == "full" else f"{record['trainable_parameters']:,} LoRA weights"
    out["seconds"] = record["seconds"]
    out["size"] = f"{out['parameters']:,} parameters ({trained} trained), {config['context']}-step context"
    out["notes"].update({
        "model_id": foundation.MODEL_IDS["chronos-2"],
        "trainable_parameters": record["trainable_parameters"],
        "peak_gpu_mib": record["peak_gpu_mib"],
        "peak_gpu_reserved_mib": record["peak_gpu_reserved_mib"],
        "training_series": key["series"],
        "training_values": key["values"],
        "loss_first_last": [record["loss"][0], record["loss"][-1]] if record["loss"] else None,
        "checkpoint": directory.name,
        "fit_reused": reused,
    })

    return out
