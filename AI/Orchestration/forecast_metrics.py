import math

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    ProcessCollector,
    generate_latest,
)

# key in ForecastMonitor.snapshot() -> (metric name, help)
GAUGES = {
    "model_mae": (
        "ai_forecast_model_mae",
        "Mean absolute error of the model over the scored readings that are in the windows",
    ),
    "naive_mae": (
        "ai_forecast_naive_mae",
        "Mean absolute error of the naive forecast (last value) over the same readings",
    ),
    "error_ratio": (
        "ai_forecast_error_ratio",
        "Median over the entities of model error / naive error; below 1 the model beats the naive forecast",
    ),
    "entities_scored": (
        "ai_forecast_entities_scored",
        "Entities (households, junctions) that have an error ratio",
    ),
    "fallback_active": (
        "ai_forecast_fallback_active",
        "1 while the naive forecast is published instead of the model's",
    ),
    "fallback_recommended": (
        "ai_forecast_fallback_recommended",
        "1 while the error ratio says the naive forecast should be published",
    ),
}


class ForecastMetrics:
    """
    Prometheus series of the forecast monitors, one label value per stream.

    The thread that handles the readings sets finished numbers; a scrape reads
    those numbers and nothing else, so it never sees the monitors' own state.
    """

    content_type = CONTENT_TYPE_LATEST

    def __init__(self, registry: CollectorRegistry | None = None):
        self.registry = registry if registry is not None else CollectorRegistry()

        self._gauges = {
            key: Gauge(name, text, ["stream"], registry=self.registry)
            for key, (name, text) in GAUGES.items()
        }
        self._pairs = Counter(
            "ai_forecast_pairs",
            "Readings that were scored against both forecasts",
            ["stream"],
            registry=self.registry,
        )

        ProcessCollector(registry=self.registry)

    def stream(self, stream: str) -> "StreamMetrics":
        return StreamMetrics(
            {key: gauge.labels(stream=stream) for key, gauge in self._gauges.items()},
            self._pairs.labels(stream=stream),
        )

    def render(self) -> bytes:
        return generate_latest(self.registry)


class StreamMetrics:
    """What a ForecastMonitor writes to; the series of one stream."""

    def __init__(self, gauges: dict, pairs):
        self._gauges = gauges
        self._pairs = pairs

    def update(self, snapshot: dict) -> None:
        for key, gauge in self._gauges.items():
            value = snapshot[key]
            gauge.set(math.nan if value is None else value)

    def pair_recorded(self) -> None:
        self._pairs.inc()
