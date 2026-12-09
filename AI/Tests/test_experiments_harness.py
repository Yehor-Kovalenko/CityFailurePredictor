import numpy as np
import pandas as pd
import pytest

from AI.Experiments import metrics
from AI.Experiments.data import build_panel, evaluation_rows, history_complete, load_electricity
from AI.Experiments.features import (
    TabularSpec,
    decode_prediction,
    encode_target,
    lag,
    last_known,
    seasonal_naive,
    tabular_features,
    trailing_level,
    trailing_mean,
)
from AI.Experiments.protocol import ELECTRICITY, TRAFFIC, Task, split_labels

# A small task so the tests can build weeks of history in a few hundred rows.
TINY = Task(
    name="tiny",
    freq="1h",
    steps_per_day=4,
    steps_per_week=8,
    seasonal_naive_lag=8,
    level_floor=0.5,
    train_end="2020-01-06",
    val_end="2020-01-09",
    test_end="2020-01-12",
)


def tiny_frame(entities=("a", "b"), hours=300, seed=0, start="2020-01-01"):
    rng = np.random.default_rng(seed)
    stamps = pd.date_range(start, periods=hours, freq="1h")

    return pd.concat([
        pd.DataFrame({"entity": name, "timestamp": stamps, "value": rng.uniform(1.0, 9.0, hours)})
        for name in entities
    ], ignore_index=True)


def tiny_panel(**kwargs):
    return build_panel(tiny_frame(**kwargs), TINY)


def with_values(panel, values):
    """The same panel with other readings (observed and filled alike)."""

    return type(panel)(
        task=panel.task,
        entities=panel.entities,
        entity=panel.entity,
        position=panel.position,
        timestamp=panel.timestamp,
        observed=values,
        filled=values,
    )


# =========================================================
# PROTOCOL
# =========================================================
@pytest.mark.parametrize("task, last_train, first_val, last_val, first_test, last_test, first_after", [
    (ELECTRICITY, "2013-05-31 23:30", "2013-06-01 00:00", "2013-09-30 23:30", "2013-10-01 00:00",
     "2014-02-28 23:30", "2014-03-01 00:00"),
    (TRAFFIC, "2016-12-31 23:00", "2017-01-01 00:00", "2017-05-31 23:00", "2017-06-01 00:00",
     "2017-06-30 23:00", "2017-07-01 00:00"),
])
def test_split_boundaries_follow_the_fixed_protocol(task, last_train, first_val, last_val, first_test, last_test,
                                                    first_after):
    stamps = pd.to_datetime([last_train, first_val, last_val, first_test, last_test, first_after])

    assert split_labels(stamps, task).tolist() == ["train", "val", "val", "test", "test", ""]


def test_splits_do_not_overlap_and_are_ordered_in_time():
    panel = tiny_panel()
    rows = evaluation_rows(panel)

    assert not set(rows.train) & set(rows.val)
    assert not set(rows.val) & set(rows.test)
    assert not set(rows.train) & set(rows.test)
    assert panel.timestamp[rows.train].max() < panel.timestamp[rows.val].min()
    assert panel.timestamp[rows.val].max() < panel.timestamp[rows.test].min()


# =========================================================
# PANEL
# =========================================================
def test_panel_puts_every_entity_on_a_regular_grid():
    frame = tiny_frame(hours=50)
    frame = frame.drop(index=[10, 11, 60]).reset_index(drop=True)

    panel = build_panel(frame, TINY)

    assert panel.entities == ("a", "b")
    assert len(panel) == 100
    assert np.isnan(panel.observed[[10, 11, 60]]).all()
    assert np.isnan(panel.observed).sum() == 3
    assert (panel.position == np.tile(np.arange(50), 2)).all()


def test_panel_fills_inputs_forward_only_and_only_over_short_gaps():
    frame = tiny_frame(entities=("a",), hours=40)
    frame = frame.drop(index=list(range(5, 8)) + list(range(20, 30))).reset_index(drop=True)

    panel = build_panel(frame, TINY, fill_limit=4)

    assert (panel.filled[5:8] == panel.observed[4]).all()
    assert (panel.filled[20:24] == panel.observed[19]).all()
    assert np.isnan(panel.filled[24:30]).all()
    assert np.isnan(panel.observed[5:8]).all()


def test_panel_never_fills_across_an_entity_boundary():
    frame = tiny_frame(hours=20)
    frame.loc[frame.index[:3], "value"] = np.nan
    frame.loc[frame.index[20:23], "value"] = np.nan

    panel = build_panel(frame.dropna(), TINY)

    # Entity b starts three hours late: its grid starts at its own first reading.
    assert len(panel) == 34
    assert not np.isnan(panel.filled).any()


def test_panel_drops_off_grid_and_duplicated_timestamps():
    frame = tiny_frame(entities=("a",), hours=10)
    extra = pd.DataFrame({
        "entity": "a",
        "timestamp": [pd.Timestamp("2020-01-01 03:17"), pd.Timestamp("2020-01-01 04:00"), pd.NaT],
        "value": [99.0, 98.0, 97.0],
    })

    panel = build_panel(pd.concat([frame, extra], ignore_index=True), TINY)

    assert len(panel) == 10
    assert not np.isin(panel.observed, [99.0, 98.0, 97.0]).any()


def test_electricity_loader_reads_null_strings_as_missing(tmp_path):
    path = tmp_path / "lcl.csv"
    path.write_text(
        "LCLid,stdorToU,DateTime,KWH/hh (per half hour) \n"
        "MAC1,Std,2013-01-01 00:00:00.0000000, 0.5 \n"
        "MAC1,Std,2013-01-01 00:30:00.0000000,Null\n"
        "MAC1,Std,2013-01-01 01:00:00.0000000, 0.7 \n"
    )

    panel = load_electricity(str(path))

    assert panel.entities == ("MAC1",)
    assert panel.observed[0] == 0.5 and np.isnan(panel.observed[1]) and panel.observed[2] == 0.7
    assert panel.filled[1] == 0.5


def test_history_complete_needs_the_full_history_inside_the_entity():
    panel = tiny_panel(hours=30)
    complete = history_complete(panel, 16)

    assert not complete[panel.position < 16].any()
    assert complete[panel.position >= 16].all()


def test_evaluation_rows_skip_missing_targets_and_incomplete_histories():
    frame = tiny_frame(entities=("a",), hours=300)
    frame = frame.drop(index=list(range(100, 120))).reset_index(drop=True)

    panel = build_panel(frame, TINY, fill_limit=4)
    rows = evaluation_rows(panel)
    used = np.concatenate([rows.train, rows.val, rows.test])

    assert not np.isnan(panel.observed[used]).any()
    # The gap is longer than the fill limit: no row may look back into it.
    assert not ((used >= 100) & (used < 120 + TINY.history)).any()
    assert used.min() == TINY.history


def test_entities_without_training_rows_are_reported_as_unseen():
    late = tiny_frame(entities=("late",), hours=150, start="2020-01-06")
    panel = build_panel(pd.concat([tiny_frame(), late], ignore_index=True), TINY)

    rows = evaluation_rows(panel)

    assert rows.seen_entities == ("a", "b")
    assert rows.unseen_entities == ("late",)
    assert "late" in set(panel.entity_names(rows.test))
    assert "late" not in set(panel.entity_names(rows.train))


# =========================================================
# FEATURES
# =========================================================
def test_lag_never_crosses_an_entity_boundary():
    values = np.arange(10, dtype=float)
    position = np.array([0, 1, 2, 3, 4, 0, 1, 2, 3, 4])

    shifted = lag(values, position, 2)

    assert np.isnan(shifted[[0, 1, 5, 6]]).all()
    assert shifted[[2, 3, 4, 7, 8, 9]].tolist() == [0, 1, 2, 5, 6, 7]

    with pytest.raises(ValueError):
        lag(values, position, 0)


def test_trailing_mean_excludes_the_target_and_other_entities():
    values = np.array([1.0, 2.0, 3.0, 4.0, 100.0, 200.0, 300.0, 400.0])
    position = np.array([0, 1, 2, 3, 0, 1, 2, 3])

    mean = trailing_mean(values, position, window=2)

    assert np.isnan(mean[[0, 1, 4, 5]]).all()
    assert mean[[2, 3, 6, 7]].tolist() == [1.5, 2.5, 150.0, 250.0]
    assert trailing_mean(values, position, window=2, gap=2)[[3, 7]].tolist() == [1.5, 150.0]

    with pytest.raises(ValueError):
        trailing_mean(values, position, window=2, gap=0)


def test_trailing_mean_is_missing_when_its_window_has_a_hole():
    values = np.array([1.0, np.nan, 3.0, 4.0, 5.0])
    position = np.arange(5)

    mean = trailing_mean(values, position, window=2)

    assert np.isnan(mean[[2, 3]]).all()
    assert mean[4] == 3.5


def test_baselines_read_the_right_past_values():
    panel = tiny_panel(hours=40)

    assert last_known(panel)[5] == panel.observed[4]
    assert last_known(panel, horizon=3)[5] == panel.observed[2]
    assert seasonal_naive(panel)[45 + 8] == panel.observed[45]
    assert np.isnan(seasonal_naive(panel)[40:48]).all()


def test_trailing_level_is_floored():
    panel = with_values(tiny_panel(hours=40), np.full(80, 0.01))

    assert (trailing_level(panel)[panel.position >= 8] == TINY.level_floor).all()


SPECS = [
    TabularSpec(recent_lags=(1, 2, 3), seasonal_lags=(4, 8), rolling_windows=(4, 8), target="absolute"),
    TabularSpec(recent_lags=(1, 2, 3), seasonal_lags=(4, 8), rolling_windows=(4, 8), target="scaled_change"),
    TabularSpec(recent_lags=(3, 2, 1), calendar=("hour", "dayofweek", "month", "dayofyear"), entity_code=True),
]


@pytest.mark.parametrize("spec", SPECS)
@pytest.mark.parametrize("horizon", [1, 4])
def test_features_do_not_depend_on_the_target_or_anything_after_the_origin(spec, horizon):
    panel = tiny_panel(hours=60)
    X, _ = tabular_features(panel, spec, horizon)
    level, last = trailing_level(panel, horizon), last_known(panel, horizon)

    row = 40
    changed = panel.observed.copy()
    changed[row - horizon + 1:60] += 1000.0
    other = with_values(panel, changed)

    X_changed, _ = tabular_features(other, spec, horizon)

    assert np.array_equal(X[row], X_changed[row], equal_nan=True)
    assert trailing_level(other, horizon)[row] == level[row]
    assert last_known(other, horizon)[row] == last[row]


@pytest.mark.parametrize("spec", SPECS)
def test_features_do_not_depend_on_other_entities(spec):
    panel = tiny_panel(hours=60)
    X, _ = tabular_features(panel, spec)

    changed = panel.observed.copy()
    changed[:60] += 1000.0
    X_changed, _ = tabular_features(with_values(panel, changed), spec)

    assert np.array_equal(X[60:], X_changed[60:], equal_nan=True)
    assert not np.array_equal(X[:60], X_changed[:60], equal_nan=True)


def test_feature_layout_matches_the_shipped_builders():
    panel = tiny_panel(hours=60)
    spec = TabularSpec(recent_lags=(3, 2, 1), calendar=("hour", "dayofweek", "month", "dayofyear"), entity_code=True)

    X, names = tabular_features(panel, spec)

    assert names == ["lag_3", "lag_2", "lag_1", "hour", "dayofweek", "month", "dayofyear", "entity_code"]
    stamp = pd.Timestamp(panel.timestamp[70])
    expected = list(panel.observed[67:70]) + [stamp.hour, stamp.dayofweek, stamp.month, stamp.dayofyear, 1]
    assert X[70].tolist() == pytest.approx(expected)


def test_seasonal_lags_shorter_than_the_horizon_are_rejected():
    with pytest.raises(ValueError):
        tabular_features(tiny_panel(hours=40), TabularSpec(recent_lags=(1,), seasonal_lags=(2,)), horizon=4)


@pytest.mark.parametrize("mode", ["absolute", "change", "scaled_change"])
def test_target_encoding_round_trips(mode):
    y, last, level = np.array([3.0, 0.5]), np.array([2.0, 1.5]), np.array([4.0, 0.5])

    encoded = encode_target(y, last, level, mode)

    assert decode_prediction(encoded, last, level, mode) == pytest.approx(y)


def test_decoded_predictions_are_never_negative():
    assert decode_prediction(np.array([-5.0]), np.array([1.0]), np.array([1.0]), "change").tolist() == [0.0]


def test_unknown_target_mode_is_rejected():
    with pytest.raises(ValueError):
        TabularSpec(recent_lags=(1,), target="relative")


# =========================================================
# METRICS
# =========================================================
def test_point_metrics():
    y, prediction = np.array([1.0, 2.0, 3.0]), np.array([1.0, 4.0, 0.0])

    assert metrics.mae(y, prediction) == pytest.approx(5 / 3)
    assert metrics.rmse(y, prediction) == pytest.approx(np.sqrt(13 / 3))
    assert metrics.skill(0.5, 1.0) == pytest.approx(0.5)
    assert metrics.skill(1.5, 1.0) == pytest.approx(-0.5)
    assert np.isnan(metrics.skill(1.0, 0.0))


def test_absolute_errors_are_averaged_over_seeds():
    y = np.array([1.0, 2.0])

    errors = metrics.mean_absolute_errors(y, [np.array([2.0, 2.0]), np.array([4.0, 0.0])])

    assert errors.tolist() == [2.0, 1.0]


def test_per_entity_table_and_share_better():
    table = metrics.per_entity_table(
        ["a", "a", "b", "b"],
        abs_error=[1.0, 3.0, 5.0, 5.0],
        abs_error_reference=[4.0, 4.0, 2.0, 2.0],
    )

    assert table.loc["a", "mae"] == 2.0 and table.loc["a", "reference_mae"] == 4.0
    assert table.loc["a", "skill"] == pytest.approx(0.5)
    assert table.loc["b", "skill"] == pytest.approx(-1.5)
    assert table["rows"].tolist() == [2, 2]
    assert metrics.share_better(table) == 0.5


def test_block_bootstrap_is_seeded():
    rng = np.random.default_rng(1)
    a, b = rng.uniform(0, 2, 400), rng.uniform(0, 2, 400)
    blocks = np.repeat(np.arange(40), 10)

    first = metrics.block_bootstrap_mae_difference(a, b, blocks, n_boot=300, seed=7)
    again = metrics.block_bootstrap_mae_difference(a, b, blocks, n_boot=300, seed=7)
    other = metrics.block_bootstrap_mae_difference(a, b, blocks, n_boot=300, seed=8)

    assert first == again
    assert (first["low"], first["high"]) != (other["low"], other["high"])
    assert first["blocks"] == 40
    assert first["low"] <= first["difference"] <= first["high"]
    assert first["difference"] == pytest.approx(a.mean() - b.mean())


def test_block_bootstrap_resamples_whole_blocks():
    # Every block has the same mean difference, so resampling blocks cannot move the estimate,
    # while resampling single rows would.
    a = np.tile([0.0, 2.0], 50)
    b = np.zeros(100)
    blocks = np.repeat(np.arange(50), 2)

    interval = metrics.block_bootstrap_mae_difference(a, b, blocks, n_boot=200, seed=0)

    assert interval["low"] == pytest.approx(1.0) and interval["high"] == pytest.approx(1.0)
    assert metrics.excludes_zero(interval)


def test_block_bootstrap_interval_covers_zero_for_pure_noise():
    rng = np.random.default_rng(3)
    a, b = rng.uniform(0, 1, 2000), rng.uniform(0, 1, 2000)

    interval = metrics.block_bootstrap_mae_difference(a, b, np.repeat(np.arange(100), 20), n_boot=500, seed=0)

    assert not metrics.excludes_zero(interval)
