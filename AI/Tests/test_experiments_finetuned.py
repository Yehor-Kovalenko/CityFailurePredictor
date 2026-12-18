import importlib.util
import json
import sys

import numpy as np
import pandas as pd
import pytest

from AI.Experiments import finetuned
from AI.Experiments.candidates import CANDIDATES, Context
from AI.Experiments.data import build_panel, evaluation_rows
from AI.Experiments.protocol import ELECTRICITY, TRAFFIC, Task
from AI.Experiments.report import build_report, refinement_table

TINY = Task(
    name="tiny",
    freq="1h",
    steps_per_day=4,
    steps_per_week=8,
    seasonal_naive_lag=8,
    level_floor=0.5,
    train_end="2020-01-09",
    val_end="2020-01-12",
    test_end="2020-01-14",
)
TRAIN_HOURS = 8 * 24


def tiny_context():
    """Entities a and b from 1 January (values count the hours); `late` starts with the validation window."""

    stamps = pd.date_range("2020-01-01", periods=320, freq="1h")
    frame = pd.concat([
        pd.DataFrame({"entity": "a", "timestamp": stamps, "value": np.arange(320.0)}),
        pd.DataFrame({"entity": "b", "timestamp": stamps, "value": 1000.0 + np.arange(320.0)}),
        pd.DataFrame({"entity": "late", "timestamp": stamps[TRAIN_HOURS:], "value": 5000.0}),
    ], ignore_index=True)
    frame.loc[(frame["entity"] == "a") & (frame["timestamp"] == "2020-01-03 05:00"), "value"] = np.nan

    panel = build_panel(frame, TINY)

    return Context(panel=panel, rows=evaluation_rows(panel), device="cpu")


def test_training_series_hold_the_training_split_of_seen_entities_only():
    context = tiny_context()

    series = finetuned.training_series(context.panel, context.rows)

    assert context.rows.unseen_entities == ("late",)
    assert [len(s) for s in series] == [TRAIN_HOURS, TRAIN_HOURS]
    # The last training hour is the newest value; nothing of the validation or test window.
    assert np.nanmax(series[0]) == TRAIN_HOURS - 1 and np.nanmax(series[1]) == 1000.0 + TRAIN_HOURS - 1
    assert min(np.nanmin(context.panel.observed[context.rows.of(split)]) for split in ("val", "test")) >= TRAIN_HOURS
    assert not np.isin(5000.0, np.concatenate(series))
    # A missing reading stays missing instead of being forward-filled into a training target.
    assert np.isnan(series[0][2 * 24 + 5]) and np.isnan(series[0]).sum() == 1
    assert series[0].dtype == np.float32


@pytest.mark.parametrize("task", [ELECTRICITY, TRAFFIC])
@pytest.mark.parametrize("horizon", [1, 24])
def test_variants_keep_the_context_inside_the_guaranteed_history(task, horizon):
    variants = finetuned.variants(task.name, horizon)

    assert list(variants) == ["lora/lr1e-5", "lora/lr1e-4", "full/lr1e-6"]
    assert {config["context"] + horizon - 1 for config in variants.values()} == {task.history}
    assert {(config["mode"], config["batch"]) for config in variants.values()} == {("lora", 64), ("full", 32)}
    assert {config["steps"] for config in variants.values()} == {finetuned.NUM_STEPS}
    assert variants["lora/lr1e-4"]["learning_rate"] == 10 * variants["lora/lr1e-5"]["learning_rate"]


def test_the_candidate_is_registered_as_a_seeded_refinement_of_zero_shot_chronos2():
    candidate = CANDIDATES["chronos2_finetuned"]

    assert candidate.seeded and candidate.samples_validation
    assert candidate.refines == "chronos2" and candidate.kind == "pretrained"
    assert set(candidate.configurations("traffic", 1)) == set(finetuned.LEARNING_RATES)
    assert [name for name, other in CANDIDATES.items() if other.refines] == ["chronos2_finetuned"]


def test_a_stored_fit_is_reused_only_for_the_same_data_configuration_and_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(finetuned, "CHECKPOINT_ROOT", tmp_path)
    series = [np.arange(5, dtype=np.float32), np.array([1.0, np.nan, 3.0], dtype=np.float32)]
    config = finetuned.variants("traffic")["lora/lr1e-5"]
    key = finetuned.fit_key("traffic", 1, config, 0, series)
    directory = finetuned.fit_directory(key)

    assert directory.parent == tmp_path and directory.name.startswith("traffic-h1-lora-seed0-")
    assert key["series"] == 2 and key["values"] == 8 and key["checksum"] == 14.0
    assert finetuned.stored_fit(directory, key) is None

    (directory / finetuned.CHECKPOINT_NAME).mkdir(parents=True)
    assert finetuned.stored_fit(directory, key) is None

    (directory / finetuned.FIT_RECORD).write_text(json.dumps({"key": key, "seconds": 3.0}))
    assert finetuned.stored_fit(directory, key)["seconds"] == 3.0

    others = [
        finetuned.fit_key("traffic", 1, config, 1, series),
        finetuned.fit_key("traffic", 2, config, 0, series),
        finetuned.fit_key("electricity", 1, config, 0, series),
        finetuned.fit_key("traffic", 1, dict(config, learning_rate=1e-4), 0, series),
        finetuned.fit_key("traffic", 1, config, 0, series[:1]),
        finetuned.fit_key("traffic", 1, config, 0, [series[0] + 1, series[1]]),
    ]

    assert len({finetuned.fit_directory(other) for other in others} | {directory}) == len(others) + 1
    assert all(finetuned.stored_fit(directory, other) is None for other in others)


@pytest.fixture
def apex_restored():
    before = sys.modules.get("apex", "absent")

    yield

    if before == "absent":
        sys.modules.pop("apex", None)
    else:
        sys.modules["apex"] = before


def test_a_foreign_apex_package_is_replaced_by_an_empty_stand_in(tmp_path, monkeypatch, apex_restored):
    package = tmp_path / "apex"
    package.mkdir()
    (package / "__init__.py").write_text("from no_such_web_framework import session\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("apex", None)

    finetuned.hide_foreign_apex()

    from apex import amp

    assert amp is None
    assert importlib.util.find_spec("apex") is not None


def test_a_missing_apex_package_is_left_alone(monkeypatch, apex_restored):
    sys.modules.pop("apex", None)
    monkeypatch.setattr(sys, "path", [])
    monkeypatch.setattr(sys, "meta_path", [finder for finder in sys.meta_path if "Path" in repr(finder)])

    finetuned.hide_foreign_apex()

    assert "apex" not in sys.modules


def test_lora_is_refused_without_peft_instead_of_silently_training_all_weights(monkeypatch):
    monkeypatch.setattr(finetuned.importlib.util, "find_spec", lambda name: None)

    finetuned.require_peft_for_lora("full")

    with pytest.raises(RuntimeError, match="peft"):
        finetuned.require_peft_for_lora("lora")

    with pytest.raises(RuntimeError, match="peft"):
        finetuned.fine_tune(tiny_context(), {"mode": "lora"}, 0, [], None)


class FakeForecaster:
    """Stands in for the fine-tuned pipeline: forecasts the last value of every window."""

    created = []

    def __init__(self, model, device, checkpoint=None):
        self.model, self.checkpoint = model, checkpoint
        FakeForecaster.created.append(self)

    def parameters(self):
        return 1000

    def to(self, device):
        return self

    def forecast(self, windows, horizon):
        return windows[:, -1].astype(float)


@pytest.fixture
def faked_fit(tmp_path, monkeypatch):
    foundation = pytest.importorskip("AI.Experiments.foundation", reason="needs torch")
    calls = []

    def fake_fine_tune(context, config, seed, series, directory):
        calls.append({"config": config, "seed": seed, "series": series, "directory": directory})
        (directory / finetuned.CHECKPOINT_NAME).mkdir(parents=True)

        return {"seconds": 12.5, "trainable_parameters": 40, "peak_gpu_mib": 2048.0,
                "peak_gpu_reserved_mib": 2100.0, "loss": [[50, 0.3], [100, 0.2]]}

    FakeForecaster.created = []
    FakeForecaster.forecast_rows = foundation.MedianForecaster.forecast_rows
    monkeypatch.setattr(finetuned, "CHECKPOINT_ROOT", tmp_path / "checkpoints")
    monkeypatch.setattr(finetuned, "fine_tune", fake_fine_tune)
    monkeypatch.setattr(foundation, "MedianForecaster", FakeForecaster)
    monkeypatch.setattr(foundation, "validation_sample",
                        lambda panel, rows, size=0, seed=0: np.arange(0, len(rows.val), 3))

    return calls


def test_fit_predict_trains_on_the_training_split_and_scores_like_the_zero_shot_model(faked_fit):
    context = tiny_context()
    panel, rows = context.panel, context.rows
    config = {"mode": "lora", "learning_rate": 1e-5, "steps": 100, "batch": 8, "context": 16}

    out = finetuned.fit_predict(context, config, 0, ("val", "test"))

    assert len(faked_fit) == 1
    fitted = np.concatenate(faked_fit[0]["series"])
    assert np.nanmax(fitted) == 1000.0 + TRAIN_HOURS - 1 and len(fitted) == 2 * TRAIN_HOURS

    # Every test row is predicted, including the entity the model was never fitted on.
    assert np.array_equal(out["predictions"]["test"], panel.observed[rows.test - 1])
    assert "late" in set(panel.entity_names(rows.test))
    scored = ~np.isnan(out["predictions"]["val"])
    assert scored.sum() == len(np.arange(0, len(rows.val), 3))

    assert FakeForecaster.created[-1].model == "chronos-2"
    assert FakeForecaster.created[-1].checkpoint == faked_fit[0]["directory"] / finetuned.CHECKPOINT_NAME
    assert out["seconds"] == 12.5 and out["parameters"] == 1000
    assert out["size"] == "1,000 parameters (40 LoRA weights trained), 16-step context"
    assert out["notes"]["peak_gpu_mib"] == 2048.0 and out["notes"]["fit_reused"] is False
    assert out["notes"]["training_series"] == 2 and out["notes"]["loss_first_last"] == [[50, 0.3], [100, 0.2]]
    assert out["latency_ms"] >= 0 and out["batch_us_per_prediction"] > 0


def test_fit_predict_does_not_train_the_same_model_twice(faked_fit):
    context = tiny_context()
    config = {"mode": "full", "learning_rate": 1e-6, "steps": 100, "batch": 8, "context": 16}

    first = finetuned.fit_predict(context, config, 0, ("val",))
    again = finetuned.fit_predict(context, config, 0, ("val", "test"))

    assert len(faked_fit) == 1
    assert again["notes"]["fit_reused"] is True and again["seconds"] == first["seconds"] == 12.5
    assert "all weights trained" in again["size"]
    assert np.array_equal(first["predictions"]["val"], again["predictions"]["val"], equal_nan=True)

    finetuned.fit_predict(context, config, 1, ("val",))
    finetuned.fit_predict(context, dict(config, learning_rate=1e-5), 0, ("val",))

    assert [call["seed"] for call in faked_fit] == [0, 1, 0]
    assert len({call["directory"] for call in faked_fit}) == 3


def test_a_checkpoint_is_loaded_through_the_chronos2_loader(monkeypatch, tmp_path):
    foundation = pytest.importorskip("AI.Experiments.foundation", reason="needs torch")
    chronos = pytest.importorskip("chronos")
    loaded = []

    monkeypatch.setattr(chronos.Chronos2Pipeline, "from_pretrained",
                        classmethod(lambda cls, source, **kwargs: loaded.append(("chronos-2 loader", source, kwargs))))
    monkeypatch.setattr(chronos.BaseChronosPipeline, "from_pretrained",
                        classmethod(lambda cls, source, **kwargs: loaded.append(("base loader", source, kwargs))))

    foundation.MedianForecaster("chronos-2", "cpu", checkpoint=tmp_path)
    foundation.MedianForecaster("chronos-2", "cpu")

    assert loaded == [("chronos-2 loader", str(tmp_path), {"device_map": "cpu"}),
                      ("base loader", "amazon/chronos-2", {"device_map": "cpu"})]


def stored_final(directory, name, kind, label, predictions, val_mae=1.0, notes=None):
    np.savez_compressed(directory / f"final_{name}.npz", val_0=np.zeros(1), test_0=predictions)
    (directory / f"final_{name}.json").write_text(json.dumps({
        "candidate": name, "label": label, "kind": kind, "variant": "default", "seeds": [0],
        "runs": [{"seed": 0, "val_mae": val_mae, "train_seconds": 2.0, "size": "-", "parameters": None,
                  "latency_ms": 3.0, "batch_us_per_prediction": None, "notes": notes}],
    }))


def test_report_compares_the_fine_tuned_model_with_zero_shot_per_entity(tmp_path):
    context = tiny_context()
    panel, rows = context.panel, context.rows
    truth = panel.observed[rows.test]
    names = panel.entity_names(rows.test)
    worse_on_b = np.where(names == "b", 3.0, 0.5)

    stored_final(tmp_path, "persistence", "baseline", "Persistence (last value)", truth + 4.0, val_mae=4.0)
    stored_final(tmp_path, "xgb", "boosted", "XGBoost, global, rich features", truth + 2.0)
    stored_final(tmp_path, "chronos2", "pretrained", "Chronos-2 (zero-shot)", truth + 1.0,
                 notes={"latency_ms_on_device": 20.0, "device": "cpu"})
    stored_final(tmp_path, "chronos2_finetuned", "pretrained", "Chronos-2 (fine-tuned)", truth + worse_on_b,
                 notes={"latency_ms_on_device": 21.0, "device": "cuda", "peak_gpu_mib": 2158.9})

    text = build_report(context, tmp_path)
    section = text.split("#### Chronos-2 (fine-tuned) against Chronos-2 (zero-shot), per entity")[1].split("####")[0]
    lines = {line.split("|")[1].strip(): [cell.strip() for cell in line.split("|")[2:-1]]
             for line in section.strip().splitlines()[2:]}

    assert list(lines) == ["all with training rows", "all unseen", "a", "b", "late"]
    assert lines["a"][1:] == ["0.500", "1.000", "-0.500 [-0.500, -0.500]", "2.000", "-1.500 [-1.500, -1.500]"]
    assert lines["b"][1:] == ["3.000", "1.000", "+2.000 [+2.000, +2.000]", "2.000", "+1.000 [+1.000, +1.000]"]
    assert lines["late"][1:3] == ["0.500", "1.000"] and lines["all unseen"] == lines["late"]
    assert lines["all with training rows"][1] == "1.750"
    assert int(lines["a"][0]) + int(lines["b"][0]) == int(lines["all with training rows"][0])

    cost = text.split("#### Size, training time and inference time")[1]
    fine_tuned_row = next(line for line in cost.splitlines() if line.startswith("| Chronos-2 (fine-tuned)"))
    zero_shot_row = next(line for line in cost.splitlines() if line.startswith("| Chronos-2 (zero-shot)"))
    assert "| 2159 | 3.00 | 21.00 |" in fine_tuned_row
    # A latency measured on the CPU is not reported as a GPU latency.
    assert "| - | 3.00 | - |" in zero_shot_row
    assert "Peak GPU MiB while training" in cost and "ms per single prediction (GPU)" in cost


def test_refinement_table_marks_differences_inside_their_interval():
    rng = np.random.default_rng(0)
    days = np.repeat(np.arange(40), 6)
    y = np.zeros(len(days))
    names = np.array(["a"] * len(days), dtype=object)
    noise = rng.normal(0.0, 1.0, len(days))
    finals = {
        "xgb": {"meta": {"label": "boosted"}, "test": [1.0 + np.zeros(len(days))]},
        "chronos2": {"meta": {"label": "zero-shot"}, "test": [1.0 + np.zeros(len(days))]},
        "chronos2_finetuned": {"meta": {"label": "fine-tuned"}, "test": [1.0 + 0.01 * noise]},
    }

    table = refinement_table(y, names, days, np.ones(len(days), dtype=bool), finals, "chronos2_finetuned", "xgb", 3)

    assert list(table["Entity"]) == ["all with training rows", "a"]
    assert table["dMAE vs zero-shot [95 %]"].str.endswith("n.s.").all()
