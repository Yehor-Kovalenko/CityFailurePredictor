import logging
import sys
from datetime import datetime, timedelta, timezone

import pytest

from AI.Orchestration.forecast_monitor import ForecastMonitor

T0 = datetime(2017, 3, 6, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def monitor(**settings):
    settings = {"window": 4, "min_pairs": 2, "min_entities": 1, **settings}
    return ForecastMonitor("traffic", HOUR, **settings)


def feed(m, entity, readings, start=0):
    """readings: (value, model forecast for the next step) for consecutive steps."""
    for offset, (value, forecast) in enumerate(readings):
        m.observe(entity, T0 + (start + offset) * HOUR, value, forecast)


def steady(m, entity, model_error, naive_error, pairs, level=100.0):
    """`pairs` paired readings whose model error and naive error are the given constants."""
    value = level
    m.observe(entity, T0, value, value + naive_error + model_error)

    for i in range(1, pairs + 1):
        value += naive_error
        m.observe(entity, T0 + i * HOUR, value, value + naive_error + model_error)


# =========================================================
# PAIRING
# =========================================================
def test_a_pair_is_the_model_error_and_the_naive_error_of_one_reading():
    m = monitor()

    feed(m, "1", [(10.0, 13.0), (12.0, None)])

    assert m.pairs_total == 1
    assert m.snapshot()["model_mae"] == 1.0
    assert m.snapshot()["naive_mae"] == 2.0


def test_first_reading_and_reading_without_a_forecast_for_it_are_not_paired():
    m = monitor()

    feed(m, "1", [(10.0, None), (12.0, 12.5), (13.0, None), (14.0, None)])

    # only 13.0 had both a forecast made for its hour and a reading the hour before
    assert m.pairs_total == 1
    assert m.snapshot()["model_mae"] == 0.5


def test_reading_after_a_gap_is_not_paired_even_though_a_forecast_was_waiting():
    m = monitor()

    m.observe("1", T0, 10.0, 11.0)
    m.observe("1", T0 + 2 * HOUR, 30.0, 31.0)

    assert m.pairs_total == 0

    m.observe("1", T0 + 3 * HOUR, 32.0, None)

    assert m.pairs_total == 1
    assert m.snapshot()["naive_mae"] == 2.0


def test_reading_off_the_time_grid_is_not_paired():
    m = monitor()

    m.observe("1", T0, 10.0, 11.0)
    m.observe("1", T0 + timedelta(minutes=59), 12.0, 13.0)

    assert m.pairs_total == 0


def test_repeated_and_older_readings_change_nothing():
    m = monitor()

    feed(m, "1", [(10.0, 13.0), (12.0, 12.0)])
    before = m.snapshot()

    m.observe("1", T0 + HOUR, 12.0, 12.0)
    m.observe("1", T0 + HOUR, 99.0, 50.0)
    m.observe("1", T0, 55.0, 60.0)

    assert m.pairs_total == 1
    assert m.snapshot() == before

    # and the forecast that was waiting for the next hour is still the first one
    m.observe("1", T0 + 2 * HOUR, 12.0, None)
    assert m.snapshot()["model_mae"] == 0.5


def test_non_finite_reading_or_forecast_is_never_part_of_a_pair():
    m = monitor()

    feed(m, "1", [(10.0, float("nan")), (11.0, 11.0), (float("inf"), 5.0), (12.0, 12.0), (13.0, None)])

    # 11.0 had no usable forecast, inf is not a reading, 12.0 follows a missing step
    assert m.pairs_total == 1
    assert m.snapshot()["model_mae"] == 1.0


def test_entities_are_scored_separately():
    m = monitor()

    feed(m, "1", [(10.0, 10.0)])
    feed(m, "2", [(50.0, 50.0), (51.0, None)])
    feed(m, "1", [(20.0, None)], start=1)

    assert m.pairs_total == 2
    assert m.snapshot()["naive_mae"] == pytest.approx((1.0 + 10.0) / 2)


# =========================================================
# AGGREGATION
# =========================================================
def test_window_keeps_only_the_latest_pairs_of_an_entity():
    m = monitor(window=3)

    steady(m, "1", model_error=5.0, naive_error=1.0, pairs=3)
    assert m.snapshot()["error_ratio"] == 5.0

    # hour 4 is still scored against the bad forecast made at hour 3; the three
    # pairs after it have a perfect model and push every older pair out
    value = 103.0
    for i in range(4, 8):
        value += 1.0
        m.observe("1", T0 + i * HOUR, value, value + 1.0)

    snapshot = m.snapshot()
    assert m.pairs_total == 7
    assert snapshot["model_mae"] == pytest.approx(0.0, abs=1e-9)
    assert snapshot["naive_mae"] == pytest.approx(1.0)
    assert snapshot["error_ratio"] == pytest.approx(0.0, abs=1e-9)


def test_stream_ratio_is_the_median_of_entity_ratios_not_a_pooled_ratio():
    m = monitor()

    # one large consumer the model is bad at, two small ones it is good at
    steady(m, "big", model_error=300.0, naive_error=100.0, pairs=4, level=5000.0)
    steady(m, "small-1", model_error=0.1, naive_error=0.2, pairs=4, level=1.0)
    steady(m, "small-2", model_error=0.1, naive_error=0.25, pairs=4, level=1.0)

    snapshot = m.snapshot()

    assert snapshot["entities_scored"] == 3
    assert snapshot["error_ratio"] == pytest.approx(0.5)
    assert snapshot["model_mae"] / snapshot["naive_mae"] > 2.9


def test_median_of_an_even_number_of_entities_is_the_mean_of_the_middle_two():
    m = monitor()

    steady(m, "1", model_error=1.0, naive_error=1.0, pairs=2)
    steady(m, "2", model_error=3.0, naive_error=1.0, pairs=2)

    assert m.snapshot()["error_ratio"] == pytest.approx(2.0)


def test_entity_with_too_few_pairs_or_a_perfect_naive_forecast_has_no_ratio():
    m = monitor(min_pairs=3)

    steady(m, "young", model_error=9.0, naive_error=1.0, pairs=2)
    steady(m, "flat", model_error=1.0, naive_error=0.0, pairs=4)

    snapshot = m.snapshot()
    assert snapshot["entities_scored"] == 0
    assert snapshot["error_ratio"] is None
    assert snapshot["model_mae"] == pytest.approx((2 * 9.0 + 4 * 1.0) / 6)


def test_state_of_one_entity_is_small_and_does_not_grow():
    m = monitor(window=48, min_pairs=24)

    steady(m, "1", model_error=1.0, naive_error=1.0, pairs=48)
    state = m._entities["1"]
    size = sys.getsizeof(state.model_errors) + sys.getsizeof(state.naive_errors)

    steady_more = [(200.0 + i, 201.0 + i) for i in range(500)]
    feed(m, "1", steady_more, start=49)

    assert len(state.model_errors) == len(state.naive_errors) == 48
    assert sys.getsizeof(state.model_errors) + sys.getsizeof(state.naive_errors) == size < 2048
    assert not hasattr(state, "__dict__")


@pytest.mark.parametrize("settings", [
    {"window": 0},
    {"min_pairs": 0},
    {"window": 4, "min_pairs": 5},
    {"min_entities": 0},
    {"margin": 1.0},
    {"margin": -0.1},
])
def test_settings_that_can_never_work_are_rejected(settings):
    with pytest.raises(ValueError):
        monitor(**settings)


def test_settings_come_from_the_monitoring_section_with_stream_defaults():
    default = ForecastMonitor.from_settings("traffic", HOUR, None, window=24, min_pairs=12, min_entities=2)
    assert (default.window, default.min_pairs, default.min_entities) == (24, 12, 2)
    assert default.margin == 0.10 and default.fallback_enabled is False

    custom = ForecastMonitor.from_settings(
        "traffic", HOUR,
        {"window": 6, "min_pairs": 3, "min_entities": 4, "margin": 0.2, "fallback_enabled": True, "future": 1},
        window=24, min_pairs=12, min_entities=2,
    )
    assert (custom.window, custom.min_pairs, custom.min_entities, custom.margin) == (6, 3, 4, 0.2)
    assert custom.fallback_enabled is True


# =========================================================
# RECOMMENDATION AND FALLBACK STATE
# =========================================================
def switches(caplog):
    return [record.getMessage() for record in caplog.records if "fallback" in record.getMessage().lower()]


def test_fallback_is_recommended_only_after_a_full_window_of_enough_entities(caplog):
    caplog.set_level(logging.INFO)
    m = monitor(window=4, min_pairs=2, min_entities=2)

    steady(m, "1", model_error=3.0, naive_error=1.0, pairs=4)
    assert m.snapshot()["error_ratio"] == 3.0
    assert m.recommended is False

    steady(m, "2", model_error=3.0, naive_error=1.0, pairs=3)
    assert m.snapshot()["entities_scored"] == 2
    assert m.recommended is False

    m.observe("2", T0 + 4 * HOUR, 104.0, None)
    assert m.recommended is True
    assert len(switches(caplog)) == 1


def test_recommendation_does_not_change_between_the_two_bounds(caplog):
    caplog.set_level(logging.INFO)
    m = monitor(window=2, min_pairs=2, margin=0.10)

    def two_pairs(start, model_error):
        feed(m, "1", [(100.0, 101.0 + model_error), (101.0, 102.0 + model_error), (102.0, None)], start=start)
        return m.snapshot()["error_ratio"]

    assert two_pairs(0, model_error=1.05) == pytest.approx(1.05)
    assert m.recommended is False

    assert two_pairs(10, model_error=1.2) == pytest.approx(1.2)
    assert m.recommended is True

    assert two_pairs(20, model_error=1.05) == pytest.approx(1.05)
    assert two_pairs(30, model_error=0.95) == pytest.approx(0.95)
    assert m.recommended is True

    assert two_pairs(40, model_error=0.8) == pytest.approx(0.8)
    assert m.recommended is False

    assert two_pairs(50, model_error=0.95) == pytest.approx(0.95)
    assert two_pairs(60, model_error=1.05) == pytest.approx(1.05)
    assert m.recommended is False

    assert len(switches(caplog)) == 2


def test_fallback_is_active_only_when_it_is_enabled():
    off, on = monitor(), monitor(fallback_enabled=True)

    for m in (off, on):
        steady(m, "1", model_error=3.0, naive_error=1.0, pairs=4)

    assert off.recommended and on.recommended
    assert off.fallback_active is False and on.fallback_active is True
    assert off.snapshot()["fallback_recommended"] == 1 and off.snapshot()["fallback_active"] == 0
    assert on.snapshot()["fallback_active"] == 1


# =========================================================
# METRICS SINK
# =========================================================
class RecordingSink:
    def __init__(self):
        self.snapshots = []
        self.pairs = 0

    def update(self, snapshot):
        self.snapshots.append(dict(snapshot))

    def pair_recorded(self):
        self.pairs += 1


def test_sink_gets_plain_numbers_at_start_and_with_every_pair():
    sink = RecordingSink()
    m = monitor(metrics=sink)

    assert sink.snapshots == [{
        "model_mae": None, "naive_mae": None, "error_ratio": None,
        "entities_scored": 0, "fallback_active": 0, "fallback_recommended": 0,
    }]

    steady(m, "1", model_error=3.0, naive_error=1.0, pairs=4)

    assert sink.pairs == 4 and len(sink.snapshots) == 5
    assert sink.snapshots[-1] == {
        "model_mae": 3.0, "naive_mae": 1.0, "error_ratio": 3.0,
        "entities_scored": 1, "fallback_active": 0, "fallback_recommended": 1,
    }
    assert all(type(value) in (int, float, type(None)) for value in sink.snapshots[-1].values())


def test_a_failing_sink_does_not_fail_the_reading_and_does_not_count_it_twice(caplog):
    class BrokenSink(RecordingSink):
        def update(self, snapshot):
            if self.snapshots:
                raise RuntimeError("registry is gone")
            super().update(snapshot)

    m = monitor(metrics=BrokenSink())

    feed(m, "1", [(10.0, 13.0), (12.0, 12.0)])
    m.observe("1", T0 + HOUR, 12.0, 12.0)

    assert m.pairs_total == 1
    assert "Forecast monitor failed" in caplog.text

    # expected here; everywhere else conftest.py turns this log line into a failure
    caplog.clear()
