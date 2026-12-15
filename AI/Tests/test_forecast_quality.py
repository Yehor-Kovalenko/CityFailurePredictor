import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from prometheus_client.parser import text_string_to_metric_families

from AI.Orchestration.forecast_metrics import ForecastMetrics
from AI.Orchestration.kafka_prediction_producer import PredictionPublishError
from AI.Orchestration.prediction_pipeline import ElectricityPredictionPipeline
from AI.Orchestration.traffic_pipeline import TrafficPredictionPipeline
from AI.Tests.test_orchestration import RecordingProducer, StubEnergyService
from AI.Tests.test_orchestration import request as electricity_request
from AI.Tests.test_traffic import StubTrafficService, detector
from AI.Tests.test_traffic import request as traffic_request

MONITORING = {"window": 4, "min_pairs": 2, "min_entities": 1, "hold_windows": 0}


def samples(metrics: ForecastMetrics) -> dict:
    """(metric name, stream) -> value, as a scrape sees it."""
    return {
        (sample.name, sample.labels["stream"]): sample.value
        for family in text_string_to_metric_families(metrics.render().decode())
        for sample in family.samples
        if "stream" in sample.labels
    }


def electricity_pipeline(prediction=0.7, monitoring=None, metrics=None, failures=0):
    service = StubEnergyService(prediction=prediction)
    service.config = {"raw": {"monitoring": {**MONITORING, **(monitoring or {})}}}
    producer = RecordingProducer(failures=failures)

    return ElectricityPredictionPipeline(service, producer, metrics=metrics), producer


def traffic_pipeline(prediction=40.0, monitoring=None, metrics=None):
    service = StubTrafficService(prediction=prediction)
    service.config = {"raw": {"monitoring": {**MONITORING, **(monitoring or {})}}}
    producer = RecordingProducer()

    return TrafficPredictionPipeline(service, producer, detector(), metrics=metrics), producer


# =========================================================
# ELECTRICITY
# =========================================================
def test_electricity_readings_are_scored_against_the_forecast_made_for_them():
    pipeline, _ = electricity_pipeline(prediction=0.7)

    # window_size = 3: the first forecast is made from the third reading
    for i, kwh in enumerate([0.5, 0.5, 0.5, 0.9, 0.6]):
        pipeline.handle(electricity_request(i, kwh=kwh))

    snapshot = pipeline.monitor.snapshot()

    assert pipeline.monitor.pairs_total == 2
    assert snapshot["model_mae"] == pytest.approx((0.2 + 0.1) / 2)
    assert snapshot["naive_mae"] == pytest.approx((0.4 + 0.3) / 2)
    assert snapshot["error_ratio"] == pytest.approx(0.3 / 0.7)


def test_negative_model_forecast_is_scored_as_the_zero_that_was_published():
    pipeline, producer = electricity_pipeline(prediction=-0.5)

    for i, kwh in enumerate([0.5, 0.5, 0.5, 0.2]):
        pipeline.handle(electricity_request(i, kwh=kwh))

    assert producer.events[0][1]["predictions"][0]["predictedKwh"] == 0.0
    assert pipeline.monitor.snapshot()["model_mae"] == pytest.approx(0.2)


def test_electricity_reading_is_scored_once_when_its_publish_is_retried_or_it_is_delivered_again():
    pipeline, producer = electricity_pipeline()

    for i in range(3):
        pipeline.handle(electricity_request(i))

    producer.failures = 1

    with pytest.raises(PredictionPublishError):
        pipeline.handle(electricity_request(3, kwh=0.9))

    assert pipeline.monitor.pairs_total == 0

    pipeline.handle(electricity_request(3, kwh=0.9))
    pipeline.handle(electricity_request(3, kwh=0.9))

    assert len(producer.events) == 3
    assert pipeline.monitor.pairs_total == 1


def test_electricity_reading_after_an_interpolated_gap_is_not_scored():
    pipeline, producer = electricity_pipeline()

    for i in (0, 1, 2, 4):
        pipeline.handle(electricity_request(i))

    # the reading at step 4 was forecast from a history with a made-up step 3
    assert len(producer.events) == 2
    assert pipeline.monitor.pairs_total == 0

    pipeline.handle(electricity_request(5))

    assert pipeline.monitor.pairs_total == 1


def test_pipeline_without_a_monitoring_section_uses_the_stream_defaults():
    electricity = ElectricityPredictionPipeline(StubEnergyService(), RecordingProducer()).monitor
    traffic = TrafficPredictionPipeline(StubTrafficService(), RecordingProducer(), detector()).monitor

    assert (electricity.stream, electricity.window, electricity.min_pairs, electricity.min_entities) == (
        "electricity", 48, 24, 10,
    )
    assert (traffic.stream, traffic.window, traffic.min_pairs, traffic.min_entities) == ("traffic", 24, 12, 2)
    assert electricity.fallback_enabled is False and traffic.fallback_enabled is False
    assert electricity.hold_windows == traffic.hold_windows == 7


def test_shipped_configs_keep_the_fallback_disabled():
    from AI.Orchestration.config_manager import ConfigManager

    manager = ConfigManager()

    for task in ("electricity", "traffic"):
        monitoring = manager.resolve(task)["raw"]["monitoring"]

        assert monitoring["fallback_enabled"] is False
        assert monitoring["margin"] == 0.10
        assert monitoring["hold_windows"] == 7


# =========================================================
# TRAFFIC
# =========================================================
def test_traffic_readings_are_scored_against_the_forecast_made_for_them():
    pipeline, _ = traffic_pipeline(prediction=40.0)

    for i, vehicles in enumerate([38, 39, 41, 44, 38]):
        pipeline.handle(traffic_request(i, "1", vehicles))

    snapshot = pipeline.monitor.snapshot()

    assert pipeline.monitor.pairs_total == 2
    assert snapshot["model_mae"] == pytest.approx((4 + 2) / 2)
    assert snapshot["naive_mae"] == pytest.approx((3 + 6) / 2)


def test_traffic_reading_is_scored_once_when_its_publish_is_retried_or_it_is_delivered_again():
    pipeline, producer = traffic_pipeline()

    for i, vehicles in enumerate([38, 39, 41]):
        pipeline.handle(traffic_request(i, "1", vehicles))

    producer.failures = 1

    with pytest.raises(PredictionPublishError):
        pipeline.handle(traffic_request(3, "1", 44))

    assert pipeline.monitor.pairs_total == 0

    pipeline.handle(traffic_request(3, "1", 44))
    pipeline.handle(traffic_request(3, "1", 44))

    assert pipeline.monitor.pairs_total == 1


def test_traffic_reading_after_a_gap_and_readings_that_are_skipped_are_not_scored():
    pipeline, _ = traffic_pipeline()

    for i, vehicles in enumerate([38, 39, 41]):
        pipeline.handle(traffic_request(i, "1", vehicles))

    pipeline.handle(traffic_request(3, "1", -5))
    pipeline.handle(traffic_request(3, "9", 40))
    pipeline.handle(traffic_request(4, "1", 40))

    assert pipeline.monitor.pairs_total == 0

    pipeline.handle(traffic_request(5, "1", 42))

    assert pipeline.monitor.pairs_total == 1


# =========================================================
# PROMETHEUS
# =========================================================
def test_every_series_exists_for_both_streams_before_any_reading():
    metrics = ForecastMetrics()
    electricity_pipeline(metrics=metrics.stream("electricity"))
    traffic_pipeline(metrics=metrics.stream("traffic"))

    scraped = samples(metrics)

    for stream in ("electricity", "traffic"):
        assert scraped[("ai_forecast_entities_scored", stream)] == 0
        assert scraped[("ai_forecast_fallback_active", stream)] == 0
        assert scraped[("ai_forecast_fallback_recommended", stream)] == 0
        assert scraped[("ai_forecast_pairs_total", stream)] == 0

        # no evidence yet is not the same as a perfect model
        for name in ("ai_forecast_error_ratio", "ai_forecast_model_mae", "ai_forecast_naive_mae"):
            assert scraped[(name, stream)] != scraped[(name, stream)]


def test_scrape_shows_what_the_monitor_computed_for_its_stream_only():
    metrics = ForecastMetrics()
    pipeline, _ = traffic_pipeline(prediction=40.0, metrics=metrics.stream("traffic"))
    electricity_pipeline(metrics=metrics.stream("electricity"))

    for i, vehicles in enumerate([38, 39, 41, 44, 38, 39, 40]):
        pipeline.handle(traffic_request(i, "1", vehicles))

    scraped = samples(metrics)
    snapshot = pipeline.monitor.snapshot()

    assert scraped[("ai_forecast_pairs_total", "traffic")] == 4
    assert scraped[("ai_forecast_model_mae", "traffic")] == pytest.approx(snapshot["model_mae"])
    assert scraped[("ai_forecast_naive_mae", "traffic")] == pytest.approx(snapshot["naive_mae"])
    assert scraped[("ai_forecast_error_ratio", "traffic")] == pytest.approx(7 / 11)
    assert scraped[("ai_forecast_entities_scored", "traffic")] == 1
    assert scraped[("ai_forecast_pairs_total", "electricity")] == 0


def test_recommendation_is_exported_while_the_disabled_fallback_stays_inactive():
    metrics = ForecastMetrics()
    pipeline, producer = traffic_pipeline(prediction=80.0, metrics=metrics.stream("traffic"))

    for i, vehicles in enumerate([38, 39, 41, 44, 38, 39, 40]):
        pipeline.handle(traffic_request(i, "1", vehicles))

    scraped = samples(metrics)

    assert scraped[("ai_forecast_error_ratio", "traffic")] > 1.1
    assert scraped[("ai_forecast_fallback_recommended", "traffic")] == 1
    assert scraped[("ai_forecast_fallback_active", "traffic")] == 0
    assert {event["modelType"] for _, event in producer.events} == {"xgboost"}


def test_scraping_while_readings_are_handled_never_fails():
    metrics = ForecastMetrics()
    pipeline, _ = electricity_pipeline(metrics=metrics.stream("electricity"))
    errors, done = [], threading.Event()

    def scrape():
        try:
            while not done.is_set():
                samples(metrics)
        except Exception as error:
            errors.append(error)

    scraper = threading.Thread(target=scrape)
    scraper.start()

    try:
        for household in range(40):
            for i in range(12):
                pipeline.handle(electricity_request(i, household=f"MAC{household}", kwh=0.1 * (i % 5)))
    finally:
        done.set()
        scraper.join(timeout=10)

    assert errors == []
    assert samples(metrics)[("ai_forecast_pairs_total", "electricity")] == 40 * 9


# =========================================================
# ENDPOINT
# =========================================================
@pytest.fixture()
def main_module(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[2])

    from AI import main

    return main


def test_metrics_endpoint_serves_the_prometheus_text_format(main_module):
    response = main_module.metrics()
    body = response.body.decode()

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"

    for stream in ("electricity", "traffic"):
        assert f'ai_forecast_error_ratio{{stream="{stream}"}}' in body
        assert f'ai_forecast_pairs_total{{stream="{stream}"}}' in body
        assert f'ai_forecast_fallback_active{{stream="{stream}"}} 0.0' in body


def test_service_pipelines_report_to_the_metrics_that_are_served(main_module):
    assert main_module.pipeline.monitor.stream == "electricity"
    assert main_module.traffic_pipeline.monitor.stream == "traffic"
    assert main_module.pipeline.monitor.fallback_enabled is False
    assert main_module.traffic_pipeline.monitor.fallback_enabled is False

    def scored(stream):
        return float(main_module.metrics().body.decode().split(f'ai_forecast_pairs_total{{stream="{stream}"}} ')[1].split()[0])

    moment = datetime(2001, 1, 1, tzinfo=timezone.utc)

    for stream, monitor in (("electricity", main_module.pipeline.monitor), ("traffic", main_module.traffic_pipeline.monitor)):
        before = scored(stream)
        monitor.observe("metrics-test", moment, 1.0, 2.0)
        monitor.observe("metrics-test", moment + monitor.step, 1.5, None)
        moment += timedelta(days=1)

        assert scored(stream) == before + 1
