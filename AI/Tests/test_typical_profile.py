import json
from datetime import datetime, timedelta, timezone

import pytest

from AI.Domain.Algorithms.typical_profile import TypicalProfile
from AI.Domain.Datasets.electricity_reading import ElectricityReading
from AI.Orchestration.config_manager import ConfigManager
from AI.Orchestration.kafka_prediction_producer import PredictionPublishError
from AI.Orchestration.prediction_event_mapper import PredictionEventMapper
from AI.Orchestration.prediction_pipeline import ElectricityPredictionPipeline
from AI.Orchestration.request_manager import Request

T0 = datetime(2013, 1, 1, tzinfo=timezone.utc)
HALF_HOUR = timedelta(minutes=30)
DAY = timedelta(days=1)


# =========================================================
# PROFILE
# =========================================================
def test_slot_is_the_half_hour_of_the_day_in_utc():
    profile = TypicalProfile()

    assert profile.slot(T0) == 0
    assert profile.slot(T0 + HALF_HOUR) == 1
    assert profile.slot(datetime(2013, 1, 1, 23, 59, tzinfo=timezone.utc)) == 47
    assert profile.slot(datetime(2013, 1, 1, 1, 0, tzinfo=timezone(timedelta(hours=1)))) == 0
    assert profile.slot(datetime(2013, 1, 1, 7, 45)) == 15


def test_unknown_household_or_slot_has_no_typical_value():
    profile = TypicalProfile()
    profile.update("MAC1", T0, 0.4)

    assert profile.typical("MAC2", T0) == (None, 0)
    assert profile.typical("MAC1", T0 + HALF_HOUR) == (None, 0)
    assert profile.typical("MAC1", T0 + DAY) == (0.4, 1)


def test_first_days_are_a_plain_mean_and_later_ones_weigh_recent_days_more():
    profile = TypicalProfile(smoothing=0.25)

    for day, kwh in enumerate([1.0, 2.0, 3.0, 4.0]):
        profile.update("MAC1", T0 + day * DAY, kwh)

    assert profile.typical("MAC1", T0) == (pytest.approx(2.5), 4)

    profile.update("MAC1", T0 + 4 * DAY, 6.5)

    assert profile.typical("MAC1", T0) == (pytest.approx(2.5 + 0.25 * (6.5 - 2.5)), 5)


def test_slots_and_households_are_independent():
    profile = TypicalProfile()
    profile.update("MAC1", T0, 1.0)
    profile.update("MAC1", T0 + HALF_HOUR, 5.0)
    profile.update("MAC2", T0, 9.0)

    assert profile.typical("MAC1", T0 + DAY) == (1.0, 1)
    assert profile.typical("MAC1", T0 + DAY + HALF_HOUR) == (5.0, 1)


def test_repeated_older_and_invalid_readings_are_ignored():
    profile = TypicalProfile()
    profile.update("MAC1", T0 + DAY, 1.0)

    profile.update("MAC1", T0 + DAY, 3.0)
    profile.update("MAC1", T0, 3.0)
    profile.update("MAC1", T0 + 2 * DAY, float("nan"))
    profile.update("MAC1", T0 + 3 * DAY, -1.0)

    assert profile.typical("MAC1", T0) == (1.0, 1)


def test_smoothing_must_be_a_share():
    with pytest.raises(ValueError, match="smoothing"):
        TypicalProfile(smoothing=0)


# =========================================================
# PIPELINE AND EVENT
# =========================================================
def request(i=0, household="MAC1", kwh=0.5):
    reading = ElectricityReading.from_kafka_event({
        "eventId": f"event-{i}",
        "source": "test",
        "householdId": household,
        "tariffType": "Std",
        "readingTimestamp": (T0 + i * HALF_HOUR).isoformat().replace("+00:00", "Z"),
        "kwh": kwh,
        "ingestedAt": "2026-01-01T00:00:00Z",
    })
    return Request(task="electricity", timestamp=reading.reading_timestamp, data=reading)


class StubEnergyService:
    window_size = 2

    def __init__(self, prediction=0.7, config=None):
        self.prediction = prediction
        if config is not None:
            self.config = config

    def predict_next(self, values):
        return {"model_type": "xgboost", "model_version": "v", "next_prediction": self.prediction, "uncertainty": None}


class RecordingProducer:
    def __init__(self):
        self.failures = 0
        self.events = []

    def publish(self, key, event):
        if self.failures:
            self.failures -= 1
            raise PredictionPublishError("broker down")
        self.events.append(event)


def make_pipeline(**service_settings):
    producer = RecordingProducer()
    return ElectricityPredictionPipeline(StubEnergyService(**service_settings), producer), producer


def test_event_carries_the_typical_value_of_the_predicted_half_hour():
    pipeline, producer = make_pipeline()

    # day 1: slots 0..3 hold 0.1, 0.2, 0.3, 0.4
    for i in range(4):
        pipeline.handle(request(i, kwh=0.1 * (i + 1)))

    # day 2, reading of slot 1 predicts slot 2
    pipeline.handle(request(48, kwh=9.0))
    pipeline.handle(request(49, kwh=9.0))

    prediction = producer.events[-1]["predictions"][0]
    assert prediction["targetTimestamp"] == "2013-01-02T01:00:00Z"
    assert prediction["typicalKwh"] == pytest.approx(0.3)
    assert prediction["typicalSamples"] == 1
    json.dumps(producer.events[-1], allow_nan=False)


def test_prediction_for_a_half_hour_never_seen_has_no_typical_value():
    pipeline, producer = make_pipeline()

    for i in range(2):
        pipeline.handle(request(i))

    prediction = producer.events[-1]["predictions"][0]
    assert prediction["typicalKwh"] is None and prediction["typicalSamples"] == 0


def test_readings_before_the_first_prediction_are_learned_too():
    pipeline, _ = make_pipeline()

    pipeline.handle(request(0, kwh=0.4))

    assert pipeline.typical.typical("MAC1", T0) == (0.4, 1)


def test_failed_publish_does_not_touch_the_profile_and_the_retry_counts_once():
    pipeline, producer = make_pipeline()
    pipeline.handle(request(0, kwh=0.4))

    producer.failures = 2
    for _ in range(2):
        with pytest.raises(PredictionPublishError):
            pipeline.handle(request(1, kwh=0.8))
        assert pipeline.typical.typical("MAC1", T0 + HALF_HOUR) == (None, 0)

    pipeline.handle(request(1, kwh=0.8))
    pipeline.handle(request(1, kwh=0.8))

    assert pipeline.typical.typical("MAC1", T0 + HALF_HOUR) == (0.8, 1)
    assert len(producer.events) == 2


def test_profile_settings_come_from_the_typical_section_of_the_config():
    pipeline, _ = make_pipeline(config={"raw": {"typical": {"smoothing": 0.5, "future_key": 1}}})
    assert pipeline.typical.smoothing == 0.5

    default, _ = make_pipeline()
    shipped = ConfigManager().resolve("electricity")["raw"]["typical"]
    assert default.typical.smoothing == shipped["smoothing"] == 0.1


def test_mapper_without_typical_value_keeps_the_fields_null():
    result = {"model_type": "xgboost", "model_version": "v", "next_prediction": 0.4, "uncertainty": None}

    prediction = PredictionEventMapper.from_energy_result(request().data, result)["predictions"][0]

    assert prediction["typicalKwh"] is None and prediction["typicalSamples"] is None
