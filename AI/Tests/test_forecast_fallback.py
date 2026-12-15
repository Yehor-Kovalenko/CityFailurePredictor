import logging

import pytest

from AI.Domain.Algorithms.traffic_anomaly import TrafficAnomalyDetector
from AI.Orchestration.prediction_pipeline import ElectricityPredictionPipeline
from AI.Orchestration.traffic_pipeline import TrafficPredictionPipeline
from AI.Tests.test_orchestration import RecordingProducer, StubEnergyService
from AI.Tests.test_orchestration import request as electricity_request
from AI.Tests.test_traffic import HOUR, T0, StubTrafficService
from AI.Tests.test_traffic import request as traffic_request

MONITORING = {"window": 4, "min_pairs": 2, "min_entities": 1, "margin": 0.10, "hold_windows": 0}
ENABLED = {**MONITORING, "fallback_enabled": True}

NAIVE = "persistence-fallback"
MODEL = "xgboost"


def comparable(events):
    """Events without the one field that is the wall clock."""
    return [(key, {name: value for name, value in event.items() if name != "generatedAt"}) for key, event in events]


def model_types(producer):
    return [event["modelType"] for _, event in producer.events]


# =========================================================
# ELECTRICITY
# =========================================================
UNCERTAINTY = {"mean": 2.0, "std": 0.5, "lower_95": 1.0, "upper_95": 3.0}

# a household around 0.5 kWh; a model that always says 2.0 loses to "last value" at once
KWH = [0.5, 0.6, 0.5, 0.4, 0.5, 0.6, 0.5, 0.4, 0.5, 0.6, 0.5, 0.4]


def electricity(monitoring, prediction=2.0, uncertainty=UNCERTAINTY):
    service = StubEnergyService(prediction=prediction, uncertainty=uncertainty)
    service.config = {"raw": {"monitoring": monitoring}}
    producer = RecordingProducer()

    return ElectricityPredictionPipeline(service, producer), service, producer


def feed_electricity(pipeline, values, household="MAC1", start=0):
    for offset, kwh in enumerate(values):
        pipeline.handle(electricity_request(start + offset, household=household, kwh=kwh))


def test_disabled_fallback_changes_nothing_that_is_published_even_when_it_is_recommended():
    recommended, _, with_recommendation = electricity(MONITORING)
    never, _, without_recommendation = electricity({**MONITORING, "min_entities": 1000})

    feed_electricity(recommended, KWH)
    feed_electricity(never, KWH)

    assert recommended.monitor.recommended is True and never.monitor.recommended is False
    assert recommended.monitor.fallback_active is False
    assert set(model_types(with_recommendation)) == {MODEL}
    assert comparable(with_recommendation.events) == comparable(without_recommendation.events)


def test_active_fallback_publishes_the_last_reading_as_the_forecast_with_an_interval():
    pipeline, _, producer = electricity(ENABLED)

    feed_electricity(pipeline, KWH)

    # window_size 3: events from reading 2 on; four pairs are complete with reading 6
    assert model_types(producer) == [MODEL] * 5 + [NAIVE] * 5
    assert pipeline.monitor.fallback_active is True

    for (_, event), kwh in zip(producer.events[5:], KWH[7:]):
        prediction = event["predictions"][0]

        assert event["modelVersion"] == "naive"
        assert prediction["predictedKwh"] == kwh
        assert prediction["confidence"] == 0.95
        assert 0.0 <= prediction["lowerBoundKwh"] <= kwh <= prediction["upperBoundKwh"]

    # short window: the wider of the largest own naive error (0.1) and the model's half-width (1.0)
    last = producer.events[-1][1]["predictions"][0]
    assert last["lowerBoundKwh"] == 0.0
    assert last["upperBoundKwh"] == pytest.approx(0.4 + 1.0)
    assert last["targetTimestamp"] == "2013-01-01T06:00:00Z"


def test_interval_comes_from_the_households_own_naive_errors_once_there_are_enough():
    pipeline, _, producer = electricity({**ENABLED, "window": 24})

    # naive errors of the 24 pairs before the last reading: 0.1 twenty-two times, then 0.3 and 0.2
    values = [0.5, 0.6] * 12 + [0.5, 0.8, 0.6, 0.6]
    feed_electricity(pipeline, values)

    prediction = producer.events[-1][1]["predictions"][0]

    # 24 errors in the window: ceil(0.95 * 25) = 24th smallest, the largest (0.3)
    assert model_types(producer)[-2:] == [MODEL, NAIVE]
    assert prediction["predictedKwh"] == 0.6
    assert prediction["lowerBoundKwh"] == pytest.approx(0.3)
    assert prediction["upperBoundKwh"] == pytest.approx(0.9)


def test_naive_forecast_is_never_published_without_an_interval():
    pipeline, _, producer = electricity(ENABLED, uncertainty=None)

    feed_electricity(pipeline, KWH)
    assert pipeline.monitor.fallback_active is True

    # a household that is new while the fallback is active: no own errors, no model interval
    feed_electricity(pipeline, [1.0, 1.1, 1.2, 1.3, 1.2], household="MAC2")

    events = [event for key, event in producer.events if key == "MAC2"]

    # its first pair is recorded only after its second forecast is out
    assert [event["modelType"] for event in events] == [MODEL, MODEL, NAIVE]
    assert events[1]["predictions"][0]["predictedKwh"] == 2.0
    assert events[1]["predictions"][0]["confidence"] is None

    for event in producer.events:
        if event[1]["modelType"] == NAIVE:
            prediction = event[1]["predictions"][0]
            assert prediction["confidence"] == 0.95
            assert prediction["lowerBoundKwh"] is not None and prediction["upperBoundKwh"] is not None

    # MAC2 after one pair: reading 1.2 +/- its only naive error, 0.1
    assert events[2]["predictions"][0]["predictedKwh"] == 1.2
    assert events[2]["predictions"][0]["lowerBoundKwh"] == pytest.approx(1.1)
    assert events[2]["predictions"][0]["upperBoundKwh"] == pytest.approx(1.3)


def test_model_is_scored_in_shadow_and_takes_over_again_without_flapping(caplog):
    caplog.set_level(logging.WARNING)
    pipeline, service, producer = electricity(ENABLED)

    feed_electricity(pipeline, KWH)
    pairs_at_switch = pipeline.monitor.pairs_total
    assert pipeline.monitor.snapshot()["model_mae"] == pytest.approx(1.5)

    # the model becomes exact: it forecasts the reading that really comes next
    readings = [0.5, 0.9, 0.3, 0.8, 0.2, 0.7, 0.3, 0.9, 0.4, 0.8]
    for offset, kwh in enumerate(readings):
        service.prediction = readings[offset + 1] if offset + 1 < len(readings) else 0.5
        pipeline.handle(electricity_request(len(KWH) + offset, kwh=kwh))

    assert pipeline.monitor.pairs_total == pairs_at_switch + len(readings)
    assert pipeline.monitor.snapshot()["model_mae"] == pytest.approx(0.0, abs=1e-9)
    assert pipeline.monitor.fallback_active is False

    # one run of each: model, naive, model
    types = model_types(producer)
    changes = [(before, after) for before, after in zip(types, types[1:]) if before != after]
    assert changes == [(MODEL, NAIVE), (NAIVE, MODEL)]

    switches = [record.getMessage() for record in caplog.records if "Forecast fallback" in record.getMessage()]
    assert len(switches) == 2
    assert "recommended stream=electricity" in switches[0] and "publishing the naive forecast" in switches[0]
    assert "no longer recommended" in switches[1] and "publishing the model forecast" in switches[1]


def test_reading_delivered_again_after_the_switch_gets_the_forecaster_it_had():
    pipeline, _, producer = electricity(ENABLED)

    # the reading at step 6 completes the window; its own forecast was still the model's
    feed_electricity(pipeline, KWH[:7])
    assert pipeline.monitor.fallback_active is True
    first = producer.events[-1]

    pipeline.handle(electricity_request(6, kwh=KWH[6]))

    assert first[1]["modelType"] == MODEL
    assert comparable([producer.events[-1]]) == comparable([first])
    assert pipeline.monitor.pairs_total == 4

    pipeline.handle(electricity_request(7, kwh=KWH[7]))
    pipeline.handle(electricity_request(7, kwh=KWH[7]))

    assert model_types(producer)[-2:] == [NAIVE, NAIVE]
    assert comparable([producer.events[-1]]) == comparable([producer.events[-2]])


def test_reading_delivered_again_keeps_its_interval_although_its_own_error_is_known_by_then():
    narrow = {"mean": 2.0, "std": 0.02, "lower_95": 1.95, "upper_95": 2.05}
    pipeline, _, producer = electricity(ENABLED, uncertainty=narrow)

    feed_electricity(pipeline, KWH[:8])
    assert pipeline.monitor.fallback_active is True

    # a jump of 1.1 kWh: larger than every naive error of this household so far (0.1)
    pipeline.handle(electricity_request(8, kwh=1.5))
    first = producer.events[-1]

    pipeline.handle(electricity_request(8, kwh=1.5))

    assert first[1]["modelType"] == NAIVE
    assert first[1]["predictions"][0]["lowerBoundKwh"] == pytest.approx(1.4)
    assert first[1]["predictions"][0]["upperBoundKwh"] == pytest.approx(1.6)
    assert comparable([producer.events[-1]]) == comparable([first])

    # the reading after it has the jump in its interval
    pipeline.handle(electricity_request(9, kwh=1.4))
    assert producer.events[-1][1]["predictions"][0]["upperBoundKwh"] == pytest.approx(1.4 + 1.1)


# =========================================================
# TRAFFIC
# =========================================================
# around 40 vehicles; a model that always says 46 is not absurd, only worse than "last value"
STEADY = [38, 42, 40, 41, 39, 42, 40, 38, 41, 40, 39, 42, 40, 41, 38, 40, 42, 39, 41, 40]

# A longer window and a worse model (60) for the tests with jams in them: during a
# jam the naive forecast is the worse one, and four pairs of it would end the fallback.
LASTING = {**ENABLED, "window": 8}


def steady(count):
    """38, 40, 42, 39, 41, 38, ...: consecutive readings differ by 2 or 3."""
    return [38 + (i * 2) % 5 for i in range(count)]


def traffic(monitoring, prediction=46.0, service=None, **detector_settings):
    service = service or StubTrafficService(prediction=prediction)
    service.config = {"raw": {"monitoring": monitoring}}
    producer = RecordingProducer()
    detector = TrafficAnomalyDetector(
        z_threshold=3.0, min_relative_deviation=0.5, congestion_thresholds={"1": 89, "2": 30}, **detector_settings
    )

    return TrafficPredictionPipeline(service, producer, detector), service, producer


def feed_traffic(pipeline, vehicles, junction="1", start=0):
    for offset, value in enumerate(vehicles):
        pipeline.handle(traffic_request(start + offset, junction, value))


def observations(producer):
    return [event["observation"] for _, event in producer.events if event["observation"]]


def test_disabled_traffic_fallback_changes_nothing_that_is_published_even_when_it_is_recommended():
    recommended, _, with_recommendation = traffic(MONITORING, alpha=0.2, window=10)
    never, _, without_recommendation = traffic({**MONITORING, "min_entities": 1000}, alpha=0.2, window=10)

    for pipeline in (recommended, never):
        feed_traffic(pipeline, STEADY)

    assert recommended.monitor.recommended is True and never.monitor.recommended is False

    for pipeline in (recommended, never):
        feed_traffic(pipeline, [95, 96, 40, 41, 2, 40], start=len(STEADY))

    assert set(model_types(with_recommendation)) == {MODEL}
    assert comparable(with_recommendation.events) == comparable(without_recommendation.events)
    assert recommended.fallback_detector is None
    assert {o["detector"] for o in observations(with_recommendation)} == {"zscore", "conformal"}
    assert {o["anomalyType"] for o in observations(with_recommendation)} == {None, "SURGE", "DROP"}


def test_active_traffic_fallback_publishes_the_last_reading_with_an_interval_and_the_congestion_verdict():
    pipeline, _, producer = traffic(ENABLED)

    feed_traffic(pipeline, STEADY[:8] + [91])

    # window_size 3: events from reading 2 on; four pairs are complete with reading 6
    assert model_types(producer) == [MODEL] * 5 + [NAIVE] * 2

    event = producer.events[-1][1]
    prediction = event["predictions"][0]

    assert event["modelVersion"] == "naive"
    assert prediction["predictedVehicles"] == 91.0
    assert prediction["targetTimestamp"] == "2017-03-06T15:00:00Z"
    assert prediction["confidence"] == 0.95
    assert prediction["lowerBoundVehicles"] <= 91.0 <= prediction["upperBoundVehicles"]
    assert prediction["congestionExpected"] is True

    # what the route planner reads is what was published
    assert pipeline.latest_forecasts()["1"]["predicted_vehicles"] == 91.0
    assert pipeline.latest_forecasts()["1"]["congestion_ratio"] == pytest.approx(91.0 / 89.0)


def test_reading_is_compared_with_the_forecast_that_was_published_for_it_across_the_switch():
    pipeline, _, producer = traffic(ENABLED)

    feed_traffic(pipeline, STEADY[:10])

    expected = [observation["expectedVehicles"] for observation in observations(producer)]

    # readings 3..7 were forecast by the model (46); the forecast published with
    # reading 7 was the first naive one, so reading 8 is compared with reading 7
    assert expected == [46.0] * 5 + [float(STEADY[7]), float(STEADY[8])]
    assert model_types(producer) == [MODEL] * 5 + [NAIVE] * 3

    for observation in observations(producer)[5:]:
        assert observation["lowerBoundVehicles"] <= observation["expectedVehicles"] <= observation["upperBoundVehicles"]


def test_surge_and_drop_are_detected_while_the_fallback_is_active_and_recalibrating():
    pipeline, _, producer = traffic(LASTING, prediction=60.0)

    # a jam of one hour, later an hour in which traffic stops
    feed_traffic(pipeline, steady(12) + [95, 41, 40, 2, 40, 41])

    assert model_types(producer) == [MODEL] * 9 + [NAIVE] * 7
    assert pipeline.monitor.fallback_active is True

    after_switch = observations(producer)[-6:]

    # each reading against the reading before it; coming back from a jam or a stop is not an anomaly
    assert [o["expectedVehicles"] for o in after_switch] == [40.0, 95.0, 41.0, 40.0, 2.0, 40.0]
    assert [o["anomalyType"] for o in after_switch] == ["SURGE", None, None, "DROP", None, None]
    assert [o["anomaly"] for o in after_switch] == [True, False, False, True, False, False]
    assert {o["detector"] for o in after_switch} == {"zscore"}
    assert after_switch[0]["anomalyScore"] == 22.0

    for observation in after_switch:
        assert observation["lowerBoundVehicles"] <= observation["expectedVehicles"] <= observation["upperBoundVehicles"]


def test_end_of_a_jam_that_lasted_is_reported_as_a_drop_because_the_naive_forecast_followed_it():
    pipeline, _, producer = traffic(LASTING, prediction=60.0)

    feed_traffic(pipeline, steady(12) + [95, 96, 40])

    # Known property of a forecast that repeats the last reading (the same as
    # test_jam_that_continues_and_a_later_drop_are_still_reported shows for a
    # model that follows a jam): the second hour of the jam is what it expects.
    assert [o["anomalyType"] for o in observations(producer)[-3:]] == ["SURGE", None, "DROP"]


def test_fallback_has_its_own_calibration_and_the_conformal_test_takes_over_again():
    # alpha 0.05: 19 scores are needed for the conformal test and for its interval
    pipeline, _, producer = traffic(LASTING, prediction=60.0, alpha=0.05, window=30)

    feed_traffic(pipeline, steady(12))

    # the model forecast readings 3..11, the first naive forecast is the one for reading 12
    assert model_types(producer) == [MODEL] * 9 + [NAIVE]
    assert len(pipeline.detector.calibration("1")) == 9
    assert pipeline.fallback_detector.calibration("1") is None

    feed_traffic(pipeline, steady(34)[12:], start=12)

    naive_observations = observations(producer)[9:]

    # 19 readings on the cold-start rule, then the conformal test with scores of the naive forecast only
    assert [o["detector"] for o in naive_observations] == ["zscore"] * 19 + ["conformal"] * 3
    assert not any(o["anomaly"] for o in naive_observations)
    assert len(pipeline.fallback_detector.calibration("1")) == 22
    assert len(pipeline.detector.calibration("1")) == 9

    # the interval of the warm fallback: the last reading +/- its largest relative naive error, 3 / 41
    prediction = producer.events[-1][1]["predictions"][0]
    assert prediction["predictedVehicles"] == 39.0
    assert prediction["lowerBoundVehicles"] == pytest.approx(39.0 * (1 - 3 / 41))
    assert prediction["upperBoundVehicles"] == pytest.approx(39.0 * (1 + 3 / 41))

    feed_traffic(pipeline, [95, 41], start=34)

    surge, back = observations(producer)[-2:]

    assert (surge["detector"], surge["anomalyType"], surge["expectedVehicles"]) == ("conformal", "SURGE", 39.0)
    assert surge["pValue"] == round(1 / 23, 6)
    assert back["anomalyType"] is None
    assert pipeline.monitor.fallback_active is True

    # not one score of the naive forecast went into the model's calibration
    assert len(pipeline.detector.calibration("1")) == 9
    assert pipeline.fallback_detector.congestion_threshold("1") == pipeline.detector.congestion_threshold("1") == 89.0
    assert pipeline.fallback_detector.alpha == 0.05 and pipeline.fallback_detector.window == 30


class SwitchableTrafficService(StubTrafficService):
    """Says 46 until `exact` is set, then the reading that really comes next."""

    def __init__(self, readings):
        super().__init__(prediction=46.0)
        self.readings = readings
        self.exact = False

    def predict_next(self, values, last_timestamp, junction_id):
        if self.exact:
            step = round((last_timestamp - T0) / HOUR)
            self.prediction = float(self.readings[min(step + 1, len(self.readings) - 1)])

        return super().predict_next(values, last_timestamp, junction_id)


def test_model_takes_over_again_with_the_calibration_it_had():
    readings = STEADY + [38, 44, 37, 45, 36, 44, 38, 45, 37, 43]
    service = SwitchableTrafficService(readings)
    pipeline, _, producer = traffic(ENABLED, service=service, alpha=0.2, window=10)

    feed_traffic(pipeline, readings[:10])
    model_scores = len(pipeline.detector.calibration("1"))
    naive_events = model_types(producer).count(NAIVE)
    assert pipeline.monitor.fallback_active is True and model_scores == 5 and naive_events == 3

    service.exact = True
    feed_traffic(pipeline, readings[10:], start=10)

    types = model_types(producer)
    assert [(a, b) for a, b in zip(types, types[1:]) if a != b] == [(MODEL, NAIVE), (NAIVE, MODEL)]
    assert pipeline.monitor.fallback_active is False

    # the model's calibration went on where it had stopped: the five old scores
    # and one for every reading it forecast since, with none of the naive ones
    model_events_since = len(types) - 5 - types.count(NAIVE)
    assert model_events_since >= 5
    assert len(pipeline.detector.calibration("1")) == min(10, model_scores + model_events_since - 1)
    assert len(pipeline.fallback_detector.calibration("1")) == types.count(NAIVE)
    assert observations(producer)[-1]["detector"] == "conformal"
    assert observations(producer)[-1]["expectedVehicles"] == float(readings[-1])


def test_traffic_reading_delivered_again_after_the_switch_gets_the_forecaster_and_interval_it_had():
    pipeline, _, producer = traffic(ENABLED)

    feed_traffic(pipeline, STEADY[:7])
    assert pipeline.monitor.fallback_active is True
    first = producer.events[-1]

    pipeline.handle(traffic_request(6, "1", STEADY[6]))

    assert first[1]["modelType"] == MODEL
    assert producer.events[-1][1]["predictions"] == first[1]["predictions"]
    assert producer.events[-1][1]["modelType"] == MODEL

    feed_traffic(pipeline, STEADY[7:9], start=7)
    pipeline.handle(traffic_request(8, "1", STEADY[8]))

    assert model_types(producer)[-3:] == [NAIVE, NAIVE, NAIVE]
    assert producer.events[-1][1]["predictions"] == producer.events[-2][1]["predictions"]

    # the reading after it is still compared with what was published for it
    pipeline.handle(traffic_request(9, "1", STEADY[9]))
    assert observations(producer)[-1]["expectedVehicles"] == float(STEADY[8])


def test_junction_without_own_errors_and_without_a_model_interval_keeps_the_model_forecast():
    class NoIntervalService(StubTrafficService):
        def predict_next(self, values, last_timestamp, junction_id):
            return {**super().predict_next(values, last_timestamp, junction_id), "uncertainty": None}

    pipeline, _, producer = traffic(ENABLED, service=NoIntervalService(prediction=46.0))

    feed_traffic(pipeline, STEADY[:8], junction="1")
    assert pipeline.monitor.fallback_active is True

    feed_traffic(pipeline, [10, 11, 12, 13, 14], junction="2")

    second = [event for key, event in producer.events if key == "2"]

    # its first pair is recorded only after its second forecast is out
    assert [event["modelType"] for event in second] == [MODEL, MODEL, NAIVE]
    assert second[1]["predictions"][0]["confidence"] is None
    assert second[2]["predictions"][0]["predictedVehicles"] == 14.0
    assert second[2]["predictions"][0]["lowerBoundVehicles"] == 13.0
    assert second[2]["predictions"][0]["upperBoundVehicles"] == 15.0

    for _, event in producer.events:
        if event["modelType"] == NAIVE:
            assert event["predictions"][0]["confidence"] == 0.95
