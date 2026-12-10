import json

import numpy as np
import pandas as pd
import pytest

from AI.Experiments import boosted, run
from AI.Experiments.candidates import CANDIDATES, Context
from AI.Experiments.data import evaluation_rows, load_traffic
from AI.Experiments.features import TabularSpec
from AI.Experiments.report import best_non_neural, build_report, load_finals


@pytest.fixture(scope="module")
def traffic_csv(tmp_path_factory):
    """Three junctions with a daily cycle; junction 3 only starts in the validation window."""

    rng = np.random.default_rng(0)
    frames = []

    for junction, start in ((1, "2016-11-01"), (2, "2016-11-01"), (3, "2017-01-01")):
        stamps = pd.date_range(start, "2017-06-30 23:00", freq="1h")
        level = 10.0 * junction + np.arange(len(stamps)) * 0.002
        vehicles = level * (1.0 + 0.5 * np.sin(2 * np.pi * stamps.hour / 24)) + rng.normal(0, 1.0, len(stamps))
        frames.append(pd.DataFrame({
            "DateTime": stamps,
            "Junction": junction,
            "Vehicles": np.round(np.maximum(vehicles, 0)),
        }))

    path = tmp_path_factory.mktemp("traffic") / "traffic.csv"
    pd.concat(frames).to_csv(path, index=False)

    return str(path)


@pytest.fixture(scope="module")
def context(traffic_csv):
    panel = load_traffic(traffic_csv)

    return Context(panel=panel, rows=evaluation_rows(panel))


def run_stage(stage, traffic_csv, out, candidates, *extra):
    run.main([stage, "--task", "traffic", "--traffic-csv", traffic_csv, "--out", str(out),
              "--candidates", candidates, "--device", "cpu", *extra])


def test_unseen_junction_is_kept_out_of_training_and_selection(context):
    assert context.rows.seen_entities == ("1", "2")
    assert context.rows.unseen_entities == ("3",)

    prediction = np.full(len(context.rows.val), np.nan)
    seen = np.isin(context.panel.entity_names(context.rows.val), ["1", "2"])
    prediction[seen] = context.panel.observed[context.rows.val][seen] + 2.0

    assert run.selection_mae(context, prediction) == pytest.approx(2.0)
    assert "3" not in set(context.panel.entity_names(context.rows.train))

    out = boosted.fit_predict_boosted(
        context.panel, context.rows, TabularSpec(recent_lags=(1, 2)), splits=("val",), time_budget_s=0.0)
    assert out["train_rows"] == int(np.isin(context.panel.entity_names(context.rows.train), ["1", "2"]).sum())


def test_missing_validation_predictions_are_an_error_unless_the_candidate_samples(context):
    prediction = context.panel.observed[context.rows.val] + 1.0
    prediction[0] = np.nan

    with pytest.raises(ValueError):
        run.selection_mae(context, prediction)

    assert run.selection_mae(context, prediction, sampled=True) == pytest.approx(1.0)


def test_boosted_model_learns_and_reports_its_cost(context):
    spec = TabularSpec(recent_lags=(1, 2, 3), seasonal_lags=(24,), rolling_windows=(24,), target="scaled_change")

    out = boosted.fit_predict_boosted(context.panel, context.rows, spec, objective="absolute", splits=("val",))
    again = boosted.fit_predict_boosted(context.panel, context.rows, spec, objective="absolute", splits=("val",))

    truth = context.panel.observed[context.rows.val]
    persistence = CANDIDATES["persistence"].fit_predict(context, {}, 0, ("val",))["predictions"]["val"]

    assert np.array_equal(out["predictions"]["val"], again["predictions"]["val"])
    assert np.abs(out["predictions"]["val"] - truth).mean() < np.abs(persistence - truth).mean()
    assert out["parameters"] > 0 and out["latency_ms"] > 0
    assert out["train_rows"] == len(context.rows.train)


def test_boosting_stops_when_the_time_budget_is_spent(context):
    spec = TabularSpec(recent_lags=(1, 2, 3), target="change")

    out = boosted.fit_predict_boosted(context.panel, context.rows, spec, splits=("val",), time_budget_s=0.0)

    assert out["notes"]["stopped_by"] == "time budget"
    assert out["size"].startswith("1 trees")
    assert len(out["predictions"]["val"]) == len(context.rows.val)


def test_shipped_recipe_uses_the_shipped_feature_layout(context):
    out = boosted.fit_predict_shipped_style(context, {}, 0, ("val",))

    assert "11 features" in out["size"]
    assert "500 trees" in out["size"]


def test_select_final_report_round_trip(traffic_csv, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(boosted, "variants", lambda task_name, horizon=1: {
        "absolute/squared": {"target": "absolute", "objective": "squared"},
        "scaled_change/squared": {"target": "scaled_change", "objective": "squared"},
    })
    monkeypatch.setattr(run, "SEEDS", (0, 1))
    names = "persistence,seasonal_naive,xgb"

    with pytest.raises(SystemExit):
        run_stage("final", traffic_csv, tmp_path, names)

    run_stage("select", traffic_csv, tmp_path, names)
    directory = tmp_path / "main" / "traffic" / "h1"
    selection = json.loads((directory / "select_xgb.json").read_text())

    assert set(selection["variants"]) == {"absolute/squared", "scaled_change/squared"}
    assert selection["chosen"] == min(selection["variants"], key=lambda v: selection["variants"][v]["val_mae"])
    assert selection["data"]["unseen_entities"] == ["3"]
    assert not list(directory.glob("final_*"))

    run_stage("final", traffic_csv, tmp_path, names)
    meta = json.loads((directory / "final_xgb.json").read_text())

    assert meta["seeds"] == [0, 1]
    assert meta["variant"] == selection["chosen"]
    assert json.loads((directory / "final_persistence.json").read_text())["seeds"] == [0]

    # A candidate that was already scored on the test split is not scored again.
    stamp = (directory / "final_xgb.npz").stat().st_mtime_ns
    run_stage("final", traffic_csv, tmp_path, names)
    assert (directory / "final_xgb.npz").stat().st_mtime_ns == stamp

    finals = load_finals(directory)
    assert list(finals) == ["persistence", "seasonal_naive", "xgb"]
    assert best_non_neural(finals) == "xgb"

    capsys.readouterr()
    run_stage("report", traffic_csv, tmp_path, names)
    text = capsys.readouterr().out

    assert "Unseen entities ['3']" in text
    assert "Entities better than XGBoost, global, rich features" in text
    assert "Paired MAE differences" not in text
    assert "Entities with training rows" in text
    assert "XGBoost, global, rich features" in text
    assert (directory / "report.md").read_text().strip() == text.strip()


def test_report_keeps_unseen_entities_out_of_the_main_table(context, traffic_csv, tmp_path):
    run_stage("select", traffic_csv, tmp_path, "persistence,seasonal_naive")
    run_stage("final", traffic_csv, tmp_path, "persistence,seasonal_naive")

    text = build_report(context, tmp_path / "main" / "traffic" / "h1")
    seen_rows = int(np.isin(context.panel.entity_names(context.rows.test), ["1", "2"]).sum())

    assert f"Entities with training rows ({seen_rows:,} test rows)" in text
    seen_table = text.split("#### Entities with training rows")[1].split("####")[0]
    unseen_table = text.split("#### Unseen entities")[1].split("####")[0]
    assert "| 0/2 |" in seen_table and "/1 |" not in seen_table
    assert "| 0/1 |" in unseen_table and "/2 |" not in unseen_table


def test_traffic_needs_an_explicit_csv_path():
    with pytest.raises(SystemExit):
        run.main(["select", "--task", "traffic"])


def test_unknown_candidates_are_rejected(traffic_csv, tmp_path):
    with pytest.raises(SystemExit):
        run_stage("select", traffic_csv, tmp_path, "no_such_model")


def test_final_can_reuse_the_selection_of_another_tag(traffic_csv, tmp_path):
    run_stage("select", traffic_csv, tmp_path, "persistence")

    with pytest.raises(SystemExit):
        run_stage("final", traffic_csv, tmp_path, "persistence", "--tag", "more-data")

    run_stage("final", traffic_csv, tmp_path, "persistence", "--tag", "more-data", "--selection-tag", "main")
    meta = json.loads((tmp_path / "more-data" / "traffic" / "h1" / "final_persistence.json").read_text())

    assert meta["selected_under_tag"] == "main"
    assert not (tmp_path / "main" / "traffic" / "h1" / "final_persistence.json").exists()

def test_final_seeds_default_to_the_protocol_and_can_be_cut_down():
    assert run.chosen_seeds(None, seeded=True) == (0, 1, 2)
    assert run.chosen_seeds("0", seeded=True) == (0,)
    assert run.chosen_seeds("2,0,2", seeded=True) == (2, 0)
    assert run.chosen_seeds("1,2", seeded=False) == (0,)
    assert run.parse_args(["final", "--task", "electricity", "--seeds", "0"]).seeds == "0"

    with pytest.raises(SystemExit):
        run.chosen_seeds("0,7", seeded=True)


def test_final_scores_only_the_requested_seeds(traffic_csv, tmp_path):
    run_stage("select", traffic_csv, tmp_path, "persistence,shipped_retrained")
    run_stage("final", traffic_csv, tmp_path, "persistence,shipped_retrained", "--seeds", "1")
    directory = tmp_path / "main" / "traffic" / "h1"

    assert json.loads((directory / "final_shipped_retrained.json").read_text())["seeds"] == [1]
    assert json.loads((directory / "final_persistence.json").read_text())["seeds"] == [0]
    assert set(np.load(directory / "final_shipped_retrained.npz").files) == {"val_1", "test_1"}


def test_select_keeps_the_inference_cost_of_every_variant(traffic_csv, tmp_path, monkeypatch):
    monkeypatch.setattr(boosted, "variants", lambda task_name, horizon=1: {
        "absolute/squared": {"target": "absolute", "objective": "squared"},
        "change/squared": {"target": "change", "objective": "squared"},
    })

    run_stage("select", traffic_csv, tmp_path, "xgb")
    variants = json.loads((tmp_path / "main" / "traffic" / "h1" / "select_xgb.json").read_text())["variants"]

    assert all(variant["latency_ms"] > 0 and "notes" in variant for variant in variants.values())
