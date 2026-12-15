import numpy as np
import pandas as pd
import pytest

from AI.Evaluation.electricity_alert_rate import (
    alert_rates,
    apply_cooldown,
    load_readings,
    model_forecast,
    persistence_forecast,
    predictions_with_typical,
    relative_flags,
)


def test_readings_file_is_cleaned(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_text(
        "LCLid,stdorToU,DateTime,KWH/hh (per half hour) \n"
        "MAC2,Std,2013-01-01 00:30:00.0000000, 0.2 \n"
        "MAC1,Std,2013-01-01 00:30:00.0000000, 0.5 \n"
        "MAC1,Std,2013-01-01 00:00:00.0000000, 0.1 \n"
        "MAC1,Std,2013-01-01 00:30:00.0000000, 0.7 \n"
        "MAC1,Std,2013-01-01 01:00:00.0000000, Null\n"
    )

    readings = load_readings(path)

    assert readings["household"].tolist() == ["MAC1", "MAC1", "MAC2"]
    assert readings["kwh"].tolist() == [0.1, 0.5, 0.2]
    assert readings["time"].iloc[1] == pd.Timestamp("2013-01-01 00:30")


def days_of_readings(values_per_day, household="MAC1"):
    """One reading at 00:00 and one at 00:30 per day."""
    rows = []
    for day, (midnight, half_past) in enumerate(values_per_day):
        start = pd.Timestamp("2013-01-01") + pd.Timedelta(days=day)
        rows.append((household, start, midnight))
        rows.append((household, start + pd.Timedelta(minutes=30), half_past))
    return pd.DataFrame(rows, columns=["household", "time", "kwh"])


def test_prediction_is_the_last_reading_and_typical_is_that_of_the_predicted_half_hour():
    readings = days_of_readings([(0.1, 0.4), (0.2, 0.6), (0.9, 0.5)])
    predictions = predictions_with_typical(readings, persistence_forecast(readings), smoothing=0.1)

    # third day, the reading of 00:00 predicts 00:30
    row = predictions.iloc[4]
    assert row["target"] == pd.Timestamp("2013-01-03 00:30")
    assert row["predicted"] == 0.9
    assert row["typical"] == pytest.approx(0.5) and row["samples"] == 2

    # the very first prediction has nothing to compare with
    assert np.isnan(predictions.iloc[0]["typical"]) and predictions.iloc[0]["samples"] == 0


class LastValueModel:
    def predict(self, X):
        return X[:, -1] - 1.0

    def predict_interval(self, X, confidence):
        return X[:, -1] - 2.0, X[:, -1] + 1.0


class TwoReadingService:
    window_size = 2
    model = LastValueModel()


def test_model_forecast_needs_an_unbroken_run_of_one_household():
    half_hour = pd.Timedelta(minutes=30)
    start = pd.Timestamp("2013-01-01")
    readings = pd.DataFrame({
        "household": ["A", "A", "A", "A", "B", "B"],
        "time": [start, start + half_hour, start + 2 * half_hour, start + 5 * half_hour, start, start + half_hour],
        "kwh": [1.0, 2.0, 0.5, 4.0, 5.0, 6.0],
    })

    forecast = model_forecast(readings, TwoReadingService())

    # no forecast from the first reading of a household or across the gap; never below zero
    assert np.isnan(forecast["predicted"]).tolist() == [True, False, False, True, True, False]
    assert forecast["predicted"].dropna().tolist() == [1.0, 0.0, 5.0]
    assert forecast["upper"].dropna().tolist() == [3.0, 1.5, 7.0]

    predictions = predictions_with_typical(readings, forecast, smoothing=0.1)
    assert predictions["target"].tolist() == [start + 2 * half_hour, start + 3 * half_hour, start + 2 * half_hour]


def test_relative_rule_needs_ratio_samples_and_floor():
    predictions = pd.DataFrame({
        "predicted": [1.0, 1.0, 0.4, 1.0, 1.0],
        "typical": [0.4, 0.6, 0.1, 0.4, np.nan],
        "samples": [7, 7, 7, 6, 0],
    })

    assert relative_flags(predictions, high_ratio=2.0, floor_kwh=0.5, min_samples=7).tolist() == [
        True, False, False, False, False,
    ]


def test_cooldown_is_per_household_and_counted_from_the_last_alert():
    start = pd.Timestamp("2013-01-01")
    predictions = pd.DataFrame({
        "household": ["A", "A", "A", "B", "A"],
        "target": [start + pd.Timedelta(hours=h) for h in (0, 5, 6, 1, 11)],
    })
    candidates = np.ones(5, dtype=bool)

    assert apply_cooldown(predictions, candidates, cooldown_hours=6).tolist() == [True, False, True, True, False]
    assert apply_cooldown(predictions, candidates, cooldown_hours=0).all()


def test_alert_rates_per_household_and_day():
    start = pd.Timestamp("2013-01-01")
    predictions = pd.DataFrame({
        "household": ["A"] * 5,
        "target": [start + pd.Timedelta(hours=12 * i) for i in range(5)],
        "predicted": [1.7, 1.0, 1.0, 0.2, 1.0],
        "upper": [1.9, 1.2, 1.2, 0.4, 1.2],
        "typical": [0.5, 0.4, 0.4, 0.4, 0.9],
        "samples": [9] * 5,
    })

    rates = alert_rates(predictions, high_ratio=2.0, floor_kwh=0.5, cooldown_hours=18, min_samples=7)

    # two days of data; absolute: the first (by its upper bound); relative: the first three, the third within the cooldown of the second
    assert rates["absolute"]["A"] == pytest.approx(1 / 2)
    assert rates["relative_alone_no_cooldown"]["A"] == pytest.approx(3 / 2)
    assert rates["relative_extra"]["A"] == pytest.approx(1 / 2)
    assert rates["both"]["A"] == pytest.approx(2 / 2)
