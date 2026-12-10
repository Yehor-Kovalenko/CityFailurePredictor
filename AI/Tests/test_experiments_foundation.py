import numpy as np
import pandas as pd
import pytest

torch = pytest.importorskip("torch")

from AI.Experiments import foundation  # noqa: E402
from AI.Experiments.candidates import CANDIDATES, Context  # noqa: E402
from AI.Experiments.data import build_panel, evaluation_rows  # noqa: E402
from AI.Experiments.protocol import ELECTRICITY, TRAFFIC, Task  # noqa: E402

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


def tiny_context(values=None):
    hours = 320
    stamps = pd.date_range("2020-01-01", periods=hours, freq="1h")
    frame = pd.concat([
        pd.DataFrame({"entity": name, "timestamp": stamps, "value": np.arange(hours) + 1000.0 * number})
        for number, name in enumerate(("a", "b"))
    ], ignore_index=True)

    if values is not None:
        frame["value"] = values

    panel = build_panel(frame, TINY)

    return Context(panel=panel, rows=evaluation_rows(panel), device="cpu")


class LastValueForecaster:
    """Stands in for a pretrained pipeline: forecasts the last value of every window."""

    def __init__(self, model, device):
        self.seen_windows = []

    def parameters(self):
        return 123

    def to(self, device):
        return self

    def forecast(self, windows, horizon):
        self.seen_windows.append(windows)

        return windows[:, -1].astype(float)

    forecast_rows = foundation.MedianForecaster.forecast_rows


@pytest.mark.parametrize("horizon", [1, 3])
def test_context_windows_end_at_the_forecast_origin(horizon):
    panel = tiny_context().panel
    rows = np.array([100, 320 + 200])

    windows = foundation.context_windows(panel, rows, 5, horizon)

    assert windows.shape == (2, 5)
    assert windows[0].tolist() == list(panel.observed[100 - horizon - 4:100 - horizon + 1])
    assert windows[1, -1] == panel.observed[320 + 200 - horizon]
    # Entity b never sees values of entity a.
    assert windows[1].min() >= 1000.0


def test_context_cannot_reach_beyond_the_guaranteed_history():
    panel = tiny_context().panel

    foundation.context_windows(panel, np.array([100]), 16, 1)

    with pytest.raises(ValueError):
        foundation.context_windows(panel, np.array([100]), 17, 1)

    with pytest.raises(ValueError):
        foundation.context_windows(panel, np.array([100]), 16, 2)


def test_context_lengths_fit_the_protocol_history():
    for task in (ELECTRICITY, TRAFFIC):
        for horizon in (1, task.steps_per_day):
            lengths = foundation.context_lengths(task, horizon)

            assert lengths["1w"] == task.steps_per_week
            assert lengths["2w"] + horizon - 1 == task.history


def test_variants_cover_models_and_context_lengths():
    assert set(foundation.bolt_variants("traffic")) == {
        "bolt-small/1w", "bolt-small/2w", "bolt-base/1w", "bolt-base/2w"}
    assert foundation.chronos2_variants("electricity") == {
        "chronos-2/1w": {"model": "chronos-2", "context": 336},
        "chronos-2/2w": {"model": "chronos-2", "context": 672},
    }
    assert CANDIDATES["chronos2"].configurations("traffic", 1)["chronos-2/2w"]["context"] == 336
    assert not CANDIDATES["chronos2"].seeded and not CANDIDATES["chronos_bolt"].seeded


def test_validation_sample_is_seeded_and_skips_unseen_entities():
    context = tiny_context()
    panel, rows = context.panel, context.rows

    sample = foundation.validation_sample(panel, rows, size=30)

    assert len(sample) == 30 and len(set(sample)) == 30
    assert np.array_equal(sample, foundation.validation_sample(panel, rows, size=30))
    assert not np.array_equal(sample, foundation.validation_sample(panel, rows, size=30, seed=1))
    assert len(foundation.validation_sample(panel, rows, size=10_000)) == len(rows.val)


def test_fit_predict_scores_every_test_row_and_only_the_validation_sample(monkeypatch):
    context = tiny_context()
    panel, rows = context.panel, context.rows
    monkeypatch.setattr(foundation, "MedianForecaster", LastValueForecaster)
    monkeypatch.setattr(foundation, "VAL_SAMPLE", 40)
    monkeypatch.setattr(foundation, "validation_sample",
                        lambda panel, rows, size=40, seed=0: np.arange(0, len(rows.val), 4))

    out = foundation.fit_predict(context, {"model": "chronos-2", "context": 8}, 0, ("val", "test"))

    assert np.array_equal(out["predictions"]["test"], panel.observed[rows.test - 1])
    assert np.isnan(out["predictions"]["val"]).sum() == len(rows.val) - len(np.arange(0, len(rows.val), 4))
    assert out["parameters"] == 123 and out["seconds"] == 0.0
    assert out["notes"]["model_id"] == "amazon/chronos-2"


def test_forecasts_are_clipped_at_zero(monkeypatch):
    context = tiny_context(values=np.full(640, -5.0))

    forecaster = LastValueForecaster("chronos-2", "cpu")

    assert forecaster.forecast_rows(context.panel, context.rows.test[:7], 8, 1, batch_size=3).tolist() == [0.0] * 7
    assert [len(w) for w in forecaster.seen_windows] == [3, 3, 1]



def test_validation_sample_never_contains_unseen_entities():
    stamps_early = pd.date_range("2020-01-01", periods=320, freq="1h")
    stamps_late = pd.date_range("2020-01-09", periods=128, freq="1h")
    frame = pd.concat([
        pd.DataFrame({"entity": "a", "timestamp": stamps_early, "value": 1.0}),
        pd.DataFrame({"entity": "late", "timestamp": stamps_late, "value": 2.0}),
    ], ignore_index=True)
    panel = build_panel(frame, TINY)
    rows = evaluation_rows(panel)

    sample = foundation.validation_sample(panel, rows, size=10_000)

    assert rows.unseen_entities == ("late",)
    assert "late" in set(panel.entity_names(rows.val))
    assert set(panel.entity_names(rows.val[sample])) == {"a"}


def test_chronos2_is_called_without_cross_learning():
    calls = {}

    class Pipeline:
        def predict_quantiles(self, inputs, **kwargs):
            calls.update(kwargs, shape=tuple(inputs.shape))

            return [torch.full((1, kwargs["prediction_length"], 1), 7.0) for _ in range(len(inputs))], None

    forecaster = foundation.MedianForecaster.__new__(foundation.MedianForecaster)
    forecaster.pipeline, forecaster.is_chronos2 = Pipeline(), True

    out = forecaster.forecast(np.zeros((3, 8), dtype=np.float32), horizon=2)

    assert out.tolist() == [7.0, 7.0, 7.0]
    assert calls["cross_learning"] is False
    assert calls["shape"] == (3, 1, 8) and calls["prediction_length"] == 2
