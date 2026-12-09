import numpy as np
import pandas as pd
import pytest

torch = pytest.importorskip("torch")

from AI.Experiments import lstm, neural  # noqa: E402
from AI.Experiments.candidates import Context  # noqa: E402
from AI.Experiments.data import build_panel, evaluation_rows  # noqa: E402
from AI.Experiments.features import last_known, trailing_level  # noqa: E402
from AI.Experiments.protocol import Task  # noqa: E402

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
ALL_CHANNELS = ("value", "daily", "weekly", "clock")


def tiny_panel(values=None, hours=320, seed=0):
    rng = np.random.default_rng(seed)
    stamps = pd.date_range("2020-01-01", periods=hours, freq="1h")
    frames = []

    for number, name in enumerate(("a", "b")):
        cycle = (5.0 + 3.0 * np.sin(2 * np.pi * np.arange(hours) / 4)) * (1 + 4 * number)
        frames.append(pd.DataFrame({"entity": name, "timestamp": stamps, "value": cycle + rng.normal(0, 0.1, hours)}))

    frame = pd.concat(frames, ignore_index=True)

    if values is not None:
        frame["value"] = values

    return build_panel(frame, TINY)


@pytest.fixture()
def context():
    panel = tiny_panel()

    return Context(panel=panel, rows=evaluation_rows(panel), device="cpu")


def rows_tensor(*rows):
    return torch.tensor(rows, dtype=torch.long)


# =========================================================
# WINDOWS
# =========================================================
@pytest.mark.parametrize("horizon", [1, 3])
def test_window_inputs_use_only_values_known_at_the_origin(horizon):
    panel = tiny_panel()
    row = 200

    changed = panel.observed.copy()
    changed[row - horizon + 1:320] += 1000.0

    before = neural.WindowSource(panel, horizon).inputs(rows_tensor(row), 8, ALL_CHANNELS)
    after = neural.WindowSource(tiny_panel(changed), horizon).inputs(rows_tensor(row), 8, ALL_CHANNELS)

    assert before.shape == (1, 7, 8)
    assert torch.equal(before, after)


def test_window_inputs_do_not_depend_on_other_entities():
    panel = tiny_panel()

    changed = panel.observed.copy()
    changed[:320] += 1000.0

    before = neural.WindowSource(panel).inputs(rows_tensor(320 + 16, 320 + 200), 9, ALL_CHANNELS)
    after = neural.WindowSource(tiny_panel(changed)).inputs(rows_tensor(320 + 16, 320 + 200), 9, ALL_CHANNELS)

    assert torch.equal(before, after)


def test_window_channels_hold_the_documented_values():
    panel = tiny_panel()
    source = neural.WindowSource(panel)
    row, level = 100, trailing_level(panel)[100]

    x = source.inputs(rows_tensor(row), 4, ALL_CHANNELS)[0].numpy()

    assert x[0] == pytest.approx(panel.observed[96:100] / level, rel=1e-5)
    assert x[1] == pytest.approx(panel.observed[93:97] / level, rel=1e-5)
    assert x[2] == pytest.approx(panel.observed[89:93] / level, rel=1e-5)
    assert x[3:, -1] == pytest.approx(neural.clock_matrix(panel.timestamp[[row]], 4)[0], abs=1e-6)


def test_scaling_is_trailing_and_per_series():
    panel = tiny_panel()
    source = neural.WindowSource(panel)

    x = source.inputs(rows_tensor(100, 320 + 100), 8, ("value",))

    # Entity b is five times larger than a; after scaling both windows average to one.
    assert x.mean(dim=(1, 2)).tolist() == pytest.approx([1.0, 1.0], rel=1e-5)
    assert source.level[100].item() == pytest.approx(panel.observed[92:100].mean(), rel=1e-5)


def test_lookback_must_fit_into_the_guaranteed_history():
    source = neural.WindowSource(tiny_panel())

    source.check_lookback(9)

    with pytest.raises(ValueError):
        source.check_lookback(10)

    with pytest.raises(ValueError):
        neural.WindowSource(tiny_panel(), horizon=5)


def test_problem_targets_and_predictions_are_in_matching_units(context):
    panel, rows = context.panel, context.rows
    problem = neural.SingleSeriesProblem(context.window_source(), rows, 8, ("value",))

    p = rows_tensor(*rows.train[:5])
    x, target, level = problem.batch(p)
    expected = (panel.observed[rows.train[:5]] - last_known(panel)[rows.train[:5]]) / trailing_level(panel)[rows.train[:5]]

    assert x.shape == (5, 1, 8)
    assert target[:, 0].numpy() == pytest.approx(expected, rel=1e-4, abs=1e-5)

    class Zero(torch.nn.Module):
        def forward(self, x):
            return torch.zeros(len(x), 1)

    # A model that predicts "no change" is the persistence forecast.
    assert problem.predict(Zero(), "test") == pytest.approx(last_known(panel)[rows.test], rel=1e-6)
    assert problem.selection_mae(Zero()) == pytest.approx(
        np.abs(panel.observed[rows.val] - last_known(panel)[rows.val]).mean(), rel=1e-5)


def test_window_grid_covers_lengths_and_channel_sets():
    grid = neural.window_grid("traffic")

    assert grid["week/value"] == {"lookback": 168, "channels": "value"}
    assert len(grid) == 4
    assert len(lstm.variants("electricity")) == 6


# =========================================================
# TRAINING
# =========================================================
def test_training_is_seeded_and_beats_persistence_on_a_clean_cycle(context):
    config = {"lookback": 8, "channels": "value+clock"}
    train_args = {"batch_size": 64, "max_rounds": 40, "patience": 40, "lr": 1e-2}

    def fit(seed):
        return neural.fit_predict_windows(
            context, lambda channels, lookback: lstm.LSTMForecaster(channels, hidden=16), config, seed,
            ("val", "test"), **train_args)

    first, again, other = fit(0), fit(0), fit(1)
    truth = context.panel.observed[context.rows.test]
    persistence = last_known(context.panel)[context.rows.test]

    assert np.array_equal(first["predictions"]["test"], again["predictions"]["test"])
    assert not np.array_equal(first["predictions"]["test"], other["predictions"]["test"])
    assert np.abs(first["predictions"]["test"] - truth).mean() < 0.5 * np.abs(persistence - truth).mean()
    assert first["parameters"] == neural.count_parameters(lstm.LSTMForecaster(5, hidden=16))
    assert first["latency_ms"] > 0 and first["batch_us_per_prediction"] > 0
    assert first["notes"]["stopped_by"] in ("early stopping", "round limit", "time budget")


def test_lstm_output_shape():
    model = lstm.LSTMForecaster(input_channels=7)

    assert model(torch.zeros(3, 7, 24)).shape == (3, 1)


# =========================================================
# MODERN WINDOW MODELS
# =========================================================
def test_patchtst_output_shape_and_patch_check():
    from AI.Experiments.patchtst import PATCHES, PatchTST

    for lookbacks in PATCHES.values():
        for lookback, (patch, stride) in lookbacks.items():
            model = PatchTST(7, lookback, patch, stride, dim=16, heads=2, layers=1).eval()
            assert model(torch.zeros(2, 7, lookback)).shape == (2, 1)

    with pytest.raises(ValueError):
        PatchTST(1, lookback=50, patch=8, stride=4)


def test_patch_models_cover_every_window_length_of_the_grid():
    from AI.Experiments.patchtst import PATCHES

    for task_name, lengths in neural.LOOKBACKS.items():
        assert set(lengths.values()) == set(PATCHES[task_name])


def test_dlinear_splits_trend_and_remainder():
    from AI.Experiments.linear_mlp import DLinear

    model = DLinear(input_channels=1, lookback=12, kernel=5)
    constant = torch.full((1, 1, 12), 3.0)

    # A constant window is all trend: the remainder branch only contributes its bias.
    with torch.no_grad():
        expected = model.trend(constant.flatten(start_dim=1)) + model.remainder.bias

    assert model(constant).shape == (1, 1)
    assert torch.allclose(model(constant), expected, atol=1e-6)
    assert DLinear(input_channels=2, lookback=8).kernel == 7


def test_tide_output_shape():
    from AI.Experiments.linear_mlp import TiDE

    assert TiDE(input_channels=7, lookback=24, hidden=16).eval()(torch.zeros(4, 7, 24)).shape == (4, 1)


def test_efficanet_output_shape_for_every_shape_of_the_grid():
    from AI.Experiments.efficanet import SHAPES, EffiCANet, variants

    for task_name, shapes in SHAPES.items():
        assert {shape["lookback"] for shape in shapes.values()} == set(neural.LOOKBACKS[task_name].values())
        assert len(variants(task_name)) == 4

        for shape in shapes.values():
            for feedback in ("multiplicative", "residual"):
                model = EffiCANet(n_vars=7, dim=8, blocks=1, feedback=feedback, **shape).eval()
                assert model(torch.zeros(2, 7, shape["lookback"])).shape == (2, 1)

    with pytest.raises(ValueError):
        EffiCANet(n_vars=7, lookback=50, stride=4)


def test_efficanet_group_convolution_mixes_variables():
    from AI.Experiments.efficanet import InterVariableGroupConv

    layer = InterVariableGroupConv(n_vars=3, dim=4, n_patches=10, window=4)
    x = torch.zeros(1, 3, 4, 10)
    changed = x.clone()
    changed[0, 2] = 1.0

    # Changing one variable changes the output of the others.
    assert layer(x).shape == (1, 3, 4, 10)
    assert not torch.allclose(layer(x)[0, 0], layer(changed)[0, 0])
