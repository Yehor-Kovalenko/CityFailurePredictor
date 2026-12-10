import json
import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from AI.Domain.Algorithms.conformal import ConformalWindow
from AI.Domain.Algorithms.traffic_anomaly import (
    CONFORMAL,
    DROP,
    SURGE,
    ZSCORE,
    TrafficAnomalyDetector,
    build_traffic_detector,
)
from AI.Domain.Datasets.traffic_reading import TrafficReading
from AI.Orchestration.config_manager import ConfigManager
from AI.Orchestration.kafka_prediction_producer import PredictionPublishError
from AI.Orchestration.request_manager import Request
from AI.Orchestration.traffic_pipeline import TrafficPredictionPipeline

T0 = datetime(2017, 3, 6, 6, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


# =========================================================
# CONFORMAL WINDOW
# =========================================================
def test_p_value_counts_scores_at_least_as_large():
    window = ConformalWindow(size=10)
    for score in (0.1, 0.2, 0.3, 0.4):
        window.add(score)

    assert window.p_value(0.5) == pytest.approx(1 / 5)
    assert window.p_value(0.3) == pytest.approx(3 / 5)
    assert window.p_value(0.0) == 1.0


def test_window_forgets_the_oldest_score():
    window = ConformalWindow(size=3)
    for score in (9.0, 0.1, 0.2, 0.3):
        window.add(score)

    assert len(window) == 3
    assert window.largest() == 0.3
    assert window.p_value(1.0) == pytest.approx(1 / 4)


def test_quantile_is_the_conformal_rank_and_unknown_when_too_few_scores():
    window = ConformalWindow(size=100)
    for score in range(1, 20):
        window.add(float(score))

    # ceil(0.95 * 20) = 19th smallest of 19 scores
    assert window.quantile(0.95) == 19.0
    assert window.quantile(0.5) == 10.0

    small = ConformalWindow(size=100)
    for score in range(1, 19):
        small.add(float(score))

    assert small.quantile(0.95) is None


def test_p_values_of_exchangeable_scores_are_valid():
    rng = np.random.default_rng(7)
    window = ConformalWindow(size=200)
    scores = rng.exponential(size=20_000)

    for score in scores[:200]:
        window.add(float(score))

    p_values = []
    for score in scores[200:]:
        p_values.append(window.p_value(float(score)))
        window.add(float(score))

    p_values = np.array(p_values)

    for alpha in (0.01, 0.05, 0.2):
        assert np.mean(p_values <= alpha) == pytest.approx(alpha, abs=0.25 * alpha + 0.002)


# =========================================================
# DETECTOR
# =========================================================
def detector(**kwargs):
    settings = {
        "z_threshold": 3.0,
        "min_relative_deviation": 0.5,
        "congestion_thresholds": {"1": 89},
        "alpha": 0.05,
        "window": 50,
        "scale_floor": 10.0,
        "max_consecutive_excluded": 3,
        **kwargs,
    }
    return TrafficAnomalyDetector(**settings)


def observe(d, junction, i, observed, expected=40.0, std=2.5):
    assessment = d.assess(junction, observed, expected, std)
    d.commit(junction, T0 + i * HOUR, assessment)
    return assessment


def warm_up(d, junction="1", n=None, expected=40.0, start=0):
    """Feeds small deviations (1..8 % of the expected value) until the detector is warm."""
    n = n or d.min_calibration
    for i in range(n):
        observe(d, junction, start + i, expected * (1 + 0.01 * (1 + i % 8)), expected)
    return start + n


def test_minimum_calibration_follows_from_alpha():
    assert detector(alpha=0.05).min_calibration == 19
    assert detector(alpha=0.01, window=200).min_calibration == 99
    assert detector(alpha=0.05, min_calibration=30).min_calibration == 30

    with pytest.raises(ValueError, match="min_calibration"):
        detector(alpha=0.01, window=200, min_calibration=50)

    with pytest.raises(ValueError, match="window"):
        detector(alpha=0.01, window=50)

    with pytest.raises(ValueError, match="alpha"):
        detector(alpha=0.0)


def test_cold_start_uses_the_zscore_rule_until_enough_scores():
    d = detector()

    first = d.assess("1", observed=80, expected=40, std=2.5)
    assert first.detector == ZSCORE and first.p_value is None
    assert first.anomaly_type == SURGE and first.score == 16.0

    i = warm_up(d, n=18)
    assert d.assess("1", 41, 40, 2.5).detector == ZSCORE

    observe(d, "1", i, 41)
    warm = d.assess("1", 41, 40, 2.5)
    assert warm.detector == CONFORMAL
    assert warm.p_value is not None and not warm.is_anomaly


def test_warm_detector_flags_by_p_value_and_direction():
    d = detector()
    warm_up(d)

    surge = d.assess("1", observed=80, expected=40, std=2.5)
    drop = d.assess("1", observed=5, expected=40, std=2.5)
    normal = d.assess("1", observed=42, expected=40, std=2.5)

    assert surge.anomaly_type == SURGE and surge.p_value == pytest.approx(1 / 20)
    assert drop.anomaly_type == DROP
    assert normal.anomaly_type is None and normal.p_value > 0.05
    # The published score keeps its meaning: signed forecast standard deviations.
    assert surge.score == 16.0 and drop.score == -14.0


def test_small_relative_deviation_is_never_an_anomaly_even_with_a_tiny_p_value():
    d = detector()
    warm_up(d)

    assessment = d.assess("1", observed=52, expected=40, std=2.5)

    assert assessment.p_value == pytest.approx(1 / 20)
    assert not assessment.is_anomaly


def test_zero_spread_does_not_matter_once_warm():
    d = detector()
    warm_up(d)

    assert d.assess("1", observed=80, expected=40, std=0).anomaly_type == SURGE
    assert not detector().assess("1", observed=80, expected=40, std=0).is_anomaly


def test_scale_makes_busy_and_quiet_junctions_comparable():
    d = detector(scale_floor=10.0)
    warm_up(d, "busy", expected=70.0)
    warm_up(d, "quiet", expected=8.0)

    # +60 % on the busy junction, +5 vehicles on the quiet one (scale is the floor, 10)
    busy = d.assess("busy", observed=112, expected=70, std=2.5)
    quiet = d.assess("quiet", observed=13, expected=8, std=2.5)

    assert busy.nonconformity == pytest.approx(0.6)
    assert quiet.nonconformity == pytest.approx(0.5)
    assert busy.anomaly_type == SURGE and quiet.anomaly_type == SURGE


def test_junctions_have_separate_calibration():
    d = detector()
    warm_up(d, "1")

    assert d.is_warm("1") and not d.is_warm("2")
    assert d.assess("2", 41, 40, 2.5).detector == ZSCORE


def test_zscore_method_never_switches_to_conformal():
    d = detector(method="zscore")
    warm_up(d, n=60)

    assert not d.is_warm("1")
    assert d.assess("1", 80, 40, 2.5).detector == ZSCORE
    assert d.interval("1", 40.0) is None

    with pytest.raises(ValueError, match="method"):
        detector(method="other")


def test_flagged_score_is_left_out_of_the_window():
    d = detector()
    i = warm_up(d)
    window = d.calibration("1")
    size, largest = len(window), window.largest()

    observe(d, "1", i, observed=400)

    assert (len(window), window.largest()) == (size, largest)
    # The next jam of the same size is still found.
    assert d.assess("1", 400, 40, 2.5).anomaly_type == SURGE


def unusual_share(d, noise):
    """Share of readings with p <= alpha, in the second and in the last sixth of the stream."""
    unusual = []

    for i, value in enumerate(noise):
        assessment = observe(d, "1", i, observed=40 * (1 + value))
        unusual.append(assessment.p_value is not None and assessment.p_value <= d.alpha)

    sixth = len(noise) // 6

    return np.mean(unusual[sixth:2 * sixth]), np.mean(unusual[-sixth:])


def test_share_cap_keeps_the_false_alarm_rate_from_drifting():
    noise = np.random.default_rng(3).exponential(scale=0.2, size=12_000)
    settings = {"alpha": 0.05, "window": 100, "min_relative_deviation": 0.0, "max_consecutive_excluded": 50}

    early, late = unusual_share(detector(**settings), noise)

    # settles near alpha + max_excluded_share = 2 * alpha
    assert late <= 0.10 + 0.02
    assert abs(late - early) < 0.03

    # Leaving out every flagged score cuts the top of the window again and again.
    _, late_without_cap = unusual_share(detector(max_excluded_share=1.0, **settings), noise)

    assert late_without_cap > 0.5


def test_flagged_scores_beyond_the_share_cap_are_added():
    d = detector(alpha=0.05, window=40, max_excluded_share=0.05)
    i = warm_up(d, n=40)
    window = d.calibration("1")
    assert d.max_excluded == 2

    # single jams with normal hours in between: only two of them may be left out
    for k in range(3):
        observe(d, "1", i + 2 * k, observed=400 + k)
        observe(d, "1", i + 2 * k + 1, observed=41)

    assert window.largest() == pytest.approx((402 - 40) / 40)

    # once the left-out readings are older than the window, there is room again
    i = warm_up(d, n=40, start=i + 6)
    largest = window.largest()
    observe(d, "1", i, observed=900)

    assert window.largest() == largest


def test_lasting_level_shift_is_absorbed_and_alarms_stop():
    d = detector(max_consecutive_excluded=3, max_excluded_share=1.0)
    i = warm_up(d)

    flags = [observe(d, "1", i + k, observed=100).is_anomaly for k in range(12)]

    # 3 readings are left out; the 4th is flagged and added; the 5th sees a
    # score as large as its own: p = 2 / 21 > alpha
    assert flags == [True] * 4 + [False] * 8


def test_commit_ignores_a_repeated_or_older_timestamp():
    d = detector()
    i = warm_up(d)
    assessment = d.assess("1", 43, 40, 2.5)

    d.commit("1", T0 + i * HOUR, assessment)
    size = len(d.calibration("1"))
    d.commit("1", T0 + i * HOUR, assessment)
    d.commit("1", T0 + (i - 5) * HOUR, assessment)

    assert len(d.calibration("1")) == size


def test_interval_comes_from_the_calibration_scores_once_warm():
    d = detector(alpha=0.05)
    assert d.interval("1", 40.0) is None

    warm_up(d, n=40)

    # scores cycle through 0.01 .. 0.08 (relative to max(expected, floor)); the
    # conformal 95 % quantile of 40 such scores is the largest, 0.08
    lower, upper = d.interval("1", 50.0)
    assert (lower, upper) == (pytest.approx(46.0), pytest.approx(54.0))

    # quiet hour: the scale is the floor and the lower bound stops at zero
    assert d.interval("1", 0.5) == (0.0, pytest.approx(1.3))


def test_interval_covers_about_95_percent_of_exchangeable_readings():
    rng = np.random.default_rng(11)
    d = detector(alpha=0.01, window=500, min_relative_deviation=10.0)
    covered = []

    for i, noise in enumerate(rng.normal(scale=0.15, size=6_000)):
        observed = 40 * (1 + noise)
        interval = d.interval("1", 40.0)
        if interval:
            covered.append(interval[0] <= observed <= interval[1])
        observe(d, "1", i, observed=observed)

    assert np.mean(covered) == pytest.approx(0.95, abs=0.01)


def test_factory_reads_the_new_settings_and_the_shipped_config_is_valid():
    d = build_traffic_detector({
        "alpha": 0.02, "window": 300, "scale_floor": 5, "max_consecutive_excluded": 4,
        "min_calibration": 60, "method": "conformal", "future_key": 1,
    })
    assert (d.alpha, d.window, d.scale_floor, d.max_consecutive_excluded, d.min_calibration) == (0.02, 300, 5.0, 4, 60)
    assert d.max_excluded_share == 0.02 and d.max_excluded == 6
    assert build_traffic_detector({"alpha": 0.02, "window": 300, "max_excluded_share": 0.1}).max_excluded == 30
    assert build_traffic_detector({"method": "zscore"}).method == ZSCORE

    shipped = build_traffic_detector(ConfigManager().resolve("traffic")["anomaly"])
    assert shipped.method == CONFORMAL
    assert shipped.min_calibration >= math.ceil(1 / shipped.alpha) - 1
    assert shipped.window >= shipped.min_calibration


# =========================================================
# PIPELINE
# =========================================================
def request(i=0, junction="1", vehicles=20):
    reading = TrafficReading.from_kafka_event({
        "eventId": f"traffic-{junction}-{i}",
        "source": "test",
        "junctionId": junction,
        "readingTimestamp": (T0 + i * HOUR).isoformat().replace("+00:00", "Z"),
        "vehicles": vehicles,
        "ingestedAt": "2026-01-01T00:00:00Z",
    })
    return Request(task="traffic", timestamp=reading.reading_timestamp, data=reading)


class StubTrafficService:
    window_size = 3

    def __init__(self, prediction=40.0, std=2.5, config=None):
        self.prediction = prediction
        self.std = std
        if config is not None:
            self.config = config

    def knows_junction(self, junction_id):
        return junction_id in ("1", "2")

    def predict_next(self, values, last_timestamp, junction_id):
        return {
            "model_type": "xgboost",
            "model_version": "v1",
            "target_timestamp": last_timestamp + HOUR,
            "next_prediction": self.prediction,
            "uncertainty": {
                "mean": self.prediction,
                "std": self.std,
                "lower_95": self.prediction - 1.96 * self.std,
                "upper_95": self.prediction + 1.96 * self.std,
            },
        }


class ReactiveTrafficService(StubTrafficService):
    """Forecasts the last reading again, like a model that follows a jam."""

    def predict_next(self, values, last_timestamp, junction_id):
        self.prediction = float(values[-1])
        return super().predict_next(values, last_timestamp, junction_id)


class RecordingProducer:
    def __init__(self):
        self.failures = 0
        self.events = []

    def publish(self, key, event):
        if self.failures:
            self.failures -= 1
            raise PredictionPublishError("broker down")
        self.events.append((key, event))


def make_pipeline(service=None, **detector_settings):
    service = service or StubTrafficService()
    producer = RecordingProducer()
    return TrafficPredictionPipeline(service, producer, detector(**detector_settings)), producer


def feed(pipeline, vehicles, junction="1", start=0):
    for offset, value in enumerate(vehicles):
        pipeline.handle(request(start + offset, junction, value))
    return start + len(vehicles)


def normal_traffic(n):
    return [40 + (i % 5) for i in range(n)]


def test_event_says_which_detector_judged_the_reading():
    pipeline, producer = make_pipeline()

    i = feed(pipeline, normal_traffic(10))
    cold = producer.events[-1][1]["observation"]
    assert cold["detector"] == "zscore" and cold["pValue"] is None

    i = feed(pipeline, normal_traffic(20), start=i)
    feed(pipeline, [95], start=i)
    warm = producer.events[-1][1]["observation"]

    assert warm["detector"] == "conformal"
    assert warm["anomalyType"] == "SURGE" and warm["anomaly"] is True
    # 27 readings had a forecast to be compared with
    assert warm["pValue"] == pytest.approx(1 / 28, abs=1e-6)
    assert warm["anomalyScore"] == 22.0
    json.dumps(producer.events[-1][1], allow_nan=False)


def test_published_interval_is_conformal_once_warm_and_is_the_one_the_reading_is_compared_with():
    pipeline, producer = make_pipeline()

    feed(pipeline, normal_traffic(4))
    cold = producer.events[-1][1]["predictions"][0]
    assert cold["upperBoundVehicles"] == pytest.approx(40 + 1.96 * 2.5)

    i = feed(pipeline, normal_traffic(30), start=4)
    forecast = producer.events[-1][1]["predictions"][0]

    # the largest of the calibration scores is 4 vehicles on a forecast of 40
    assert forecast["confidence"] == 0.95
    assert forecast["lowerBoundVehicles"] == pytest.approx(36.0)
    assert forecast["upperBoundVehicles"] == pytest.approx(44.0)

    feed(pipeline, [41], start=i)
    observation = producer.events[-1][1]["observation"]
    assert observation["lowerBoundVehicles"] == pytest.approx(36.0)
    assert observation["upperBoundVehicles"] == pytest.approx(44.0)


def test_failed_publish_leaves_the_calibration_untouched_and_the_retry_counts_once():
    pipeline, producer = make_pipeline()
    i = feed(pipeline, normal_traffic(30))
    window = pipeline.detector.calibration("1")
    size = len(window)

    producer.failures = 2
    for _ in range(2):
        with pytest.raises(PredictionPublishError):
            pipeline.handle(request(i, "1", 43))
        assert len(window) == size

    pipeline.handle(request(i, "1", 43))
    assert len(window) == size + 1
    published = producer.events[-1][1]["observation"]

    # Redelivery of a reading that was already published: nothing is counted again.
    pipeline.handle(request(i, "1", 43))
    assert len(window) == size + 1
    assert published["pValue"] is not None


def test_retried_reading_gets_the_same_verdict():
    pipeline, producer = make_pipeline()
    i = feed(pipeline, normal_traffic(30))

    producer.failures = 1
    with pytest.raises(PredictionPublishError):
        pipeline.handle(request(i, "1", 95))
    pipeline.handle(request(i, "1", 95))

    observation = producer.events[-1][1]["observation"]
    assert observation["anomalyType"] == "SURGE" and observation["pValue"] == pytest.approx(1 / 28, abs=1e-6)


def test_redelivered_reading_does_not_forget_that_a_jam_is_going_on():
    pipeline, producer = make_pipeline(service=ReactiveTrafficService())
    i = feed(pipeline, [40] * 30)

    feed(pipeline, [95], start=i)
    feed(pipeline, [95], start=i)
    feed(pipeline, [41], start=i + 1)

    observations = [event["observation"] for _, event in producer.events[-3:]]
    assert observations[0]["anomalyType"] == "SURGE"
    assert observations[1] is None
    assert observations[2]["anomalyType"] is None


def test_end_of_a_jam_is_not_a_new_anomaly_for_the_conformal_detector():
    pipeline, producer = make_pipeline(service=ReactiveTrafficService())
    i = feed(pipeline, [40, 41, 40, 39] * 8)

    feed(pipeline, [95, 41, 40], start=i)

    observations = [event["observation"] for _, event in producer.events[-3:]]
    assert [o["detector"] for o in observations] == ["conformal"] * 3
    assert [o["anomalyType"] for o in observations] == ["SURGE", None, None]


def test_prediction_carries_the_junction_location_from_the_config():
    locations = {"1": {"lat": 51.7592, "lon": 19.4559}}
    service = StubTrafficService(config={"raw": {"junction_locations": locations}})
    pipeline, producer = make_pipeline(service=service)

    feed(pipeline, [38, 39, 41], junction="1")
    feed(pipeline, [38, 39, 41], junction="2")

    assert producer.events[0][1]["predictions"][0]["junctionLocation"] == {"lat": 51.7592, "lon": 19.4559}
    assert producer.events[1][1]["predictions"][0]["junctionLocation"] is None


def test_service_without_config_publishes_no_location():
    pipeline, producer = make_pipeline()

    feed(pipeline, [38, 39, 41])

    assert producer.events[0][1]["predictions"][0]["junctionLocation"] is None


class NoUncertaintyService(StubTrafficService):
    def predict_next(self, values, last_timestamp, junction_id):
        return {**super().predict_next(values, last_timestamp, junction_id), "uncertainty": None}


def test_model_without_uncertainty_still_warms_up_the_detector():
    pipeline, producer = make_pipeline(service=NoUncertaintyService())

    i = feed(pipeline, normal_traffic(10))
    cold = producer.events[-1][1]
    assert cold["observation"]["anomaly"] is False and cold["observation"]["lowerBoundVehicles"] is None
    assert cold["predictions"][0]["confidence"] is None

    i = feed(pipeline, normal_traffic(20), start=i)
    feed(pipeline, [95], start=i)
    warm = producer.events[-1][1]

    assert warm["observation"]["anomalyType"] == "SURGE" and warm["observation"]["anomalyScore"] == 0.0
    assert warm["predictions"][0]["confidence"] == 0.95
    json.dumps(warm, allow_nan=False)


def test_redelivered_reading_publishes_the_interval_it_published_the_first_time():
    pipeline, producer = make_pipeline()
    i = feed(pipeline, normal_traffic(30))

    # 47 on a forecast of 40 is a new largest score, so the quantile moves once it is counted
    feed(pipeline, [47], start=i)
    first = producer.events[-1][1]["predictions"][0]
    feed(pipeline, [47], start=i)
    again = producer.events[-1][1]["predictions"][0]
    feed(pipeline, [41], start=i + 1)
    observation = producer.events[-1][1]["observation"]

    assert first["upperBoundVehicles"] == pytest.approx(44.0)
    assert (again["lowerBoundVehicles"], again["upperBoundVehicles"]) == (
        first["lowerBoundVehicles"], first["upperBoundVehicles"],
    )
    assert observation["upperBoundVehicles"] == first["upperBoundVehicles"]


def test_share_of_zero_leaves_no_score_out():
    d = detector(max_excluded_share=0)
    i = warm_up(d)
    size = len(d.calibration("1"))

    assert observe(d, "1", i, observed=400).is_anomaly
    assert len(d.calibration("1")) == size + 1
