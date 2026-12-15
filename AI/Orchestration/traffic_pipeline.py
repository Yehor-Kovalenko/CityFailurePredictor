import logging
import math
import threading
from datetime import timedelta

from AI.Domain.Algorithms.traffic_anomaly import TrafficAnomalyDetector
from AI.Orchestration.forecast_monitor import FALLBACK_MODEL_TYPE, ForecastMonitor
from AI.Orchestration.prediction_event_mapper import PredictionEventMapper, to_java_instant
from AI.Orchestration.reading_history import ReadingHistory

logger = logging.getLogger(__name__)

HOUR = timedelta(hours=1)


class TrafficPredictionPipeline:
    """
    Turns one traffic reading into one published event that says:

    - whether the reading itself is an anomaly compared with the forecast that
      was made for its hour,
    - what is expected in the next hour and whether that means congestion.
    """

    def __init__(
            self,
            traffic_service,
            producer,
            detector: TrafficAnomalyDetector,
            history: ReadingHistory | None = None,
            junction_locations: dict | None = None,
            metrics=None,
    ):
        self.traffic_service = traffic_service
        self.producer = producer
        self.detector = detector
        self.history = history or ReadingHistory(window_size=traffic_service.window_size, step=HOUR)

        raw_config = getattr(traffic_service, "config", {}).get("raw", {})

        if junction_locations is None:
            junction_locations = raw_config.get("junction_locations", {})

        self.junction_locations = {str(junction): location for junction, location in junction_locations.items()}

        # one day of hours per junction
        self.monitor = ForecastMonitor.from_settings(
            "traffic", HOUR, raw_config.get("monitoring"), metrics=metrics,
            window=24, min_pairs=12, min_entities=2,
        )

        # Calibration of the naive forecast; made when the fallback is first used.
        self.fallback_detector: TrafficAnomalyDetector | None = None

        # junction id -> forecast published for the next expected reading
        self._forecasts: dict[str, dict] = {}

        # What other threads may read (see latest_forecasts)
        self._latest: dict[str, dict] = {}
        self._latest_lock = threading.Lock()

    def handle(self, request) -> None:
        reading = request.data
        junction_id = reading.junction_id

        logger.info(
            "Received traffic reading junction_id=%s timestamp=%s vehicles=%s",
            junction_id,
            reading.reading_timestamp,
            reading.vehicles,
        )

        if not self.traffic_service.knows_junction(junction_id):
            logger.warning("Ignoring reading of junction_id=%s: the model was not trained on it", junction_id)
            return

        if not math.isfinite(reading.vehicles) or reading.vehicles < 0:
            logger.warning("Ignoring invalid reading junction_id=%s vehicles=%s", junction_id, reading.vehicles)
            return

        observation, assessment = self._assess_observation(reading)

        window = self.history.add(junction_id, reading.reading_timestamp, float(reading.vehicles))

        if window is None:
            logger.info(
                "No prediction for junction_id=%s history=%s required=%s",
                junction_id,
                self.history.size(junction_id),
                self.history.window_size,
            )
            return

        result = self.traffic_service.predict_next(window, reading.reading_timestamp, junction_id)

        if not math.isfinite(result["next_prediction"]):
            logger.error("Model returned a non-finite prediction for junction_id=%s; nothing published", junction_id)
            return

        model_predicted = max(0.0, result["next_prediction"])

        # The model's forecast, or the last reading while the fallback is active.
        published = self.monitor.forecast_to_publish(
            junction_id, reading.reading_timestamp, reading.vehicles, result,
        )
        predicted = max(0.0, published["next_prediction"])

        congestion = {
            "threshold": self.detector.congestion_threshold(junction_id),
            "expected": self.detector.congestion_expected(junction_id, predicted),
        }

        interval = self._interval(junction_id, published, predicted)

        event = PredictionEventMapper.from_traffic_result(
            reading=reading,
            inference_result=published,
            observation=observation,
            congestion=congestion,
            interval=interval,
            junction_location=self.junction_locations.get(junction_id),
        )

        self.producer.publish(key=junction_id, event=event)

        # Everything below happens only after a successful publish, so a retry
        # of this reading is compared with the same forecast and the same
        # calibration scores, and is counted once.
        if assessment is not None:
            self._detector_of(self._forecasts[junction_id]).commit(junction_id, reading.reading_timestamp, assessment)

        self._forecasts[junction_id] = {
            **published,
            "interval": interval,
            "made_after_anomaly": self._anomaly_going_on(junction_id, published, observation),
        }

        threshold = congestion["threshold"]

        with self._latest_lock:
            self._latest[junction_id] = {
                "target_timestamp": published["target_timestamp"],
                "predicted_vehicles": predicted,
                "congestion_threshold": threshold,
                "congestion_ratio": predicted / threshold if threshold else None,
            }

        logger.info(
            "Traffic prediction published junction_id=%s predicted=%.1f congestion=%s anomaly=%s",
            junction_id,
            predicted,
            congestion["expected"],
            observation["anomalyType"] if observation else None,
        )

        # The model is scored also while the fallback is published instead.
        self.monitor.observe(
            junction_id, reading.reading_timestamp, reading.vehicles, model_predicted, published=published,
        )

    def latest_forecasts(self) -> dict[str, dict]:
        """
        Latest published forecast per junction id: target_timestamp,
        predicted_vehicles, congestion_threshold and congestion_ratio
        (predicted / threshold, None without a threshold). Returns a copy and is
        safe to call from another thread, e.g. a request handler.
        """
        with self._latest_lock:
            return {junction_id: dict(forecast) for junction_id, forecast in self._latest.items()}

    def _detector_of(self, forecast: dict) -> TrafficAnomalyDetector:
        """
        The detector that holds the calibration of the forecaster that made
        `forecast`. Errors of the model and of the naive forecast are
        distributed differently, so their scores are never put in one window.
        A forecaster that takes over goes on with the scores it has from the
        last time it was published: none at first, so the cold-start rule
        applies until it has enough of its own.
        """
        if forecast["model_type"] != FALLBACK_MODEL_TYPE:
            return self.detector

        if self.fallback_detector is None:
            self.fallback_detector = self.detector.empty_copy()

        return self.fallback_detector

    def _interval(self, junction_id, result, predicted) -> tuple[float, float] | None:
        """95 % interval of a forecast: conformal once the junction is warm, else the forecaster's own."""

        # The same reading again (redelivery): the hour keeps the interval
        # that was published for it the first time.
        previous = self._forecasts.get(junction_id)

        if previous and previous["target_timestamp"] == result["target_timestamp"]:
            return previous["interval"]

        uncertainty = result.get("uncertainty")
        interval = self._detector_of(result).interval(junction_id, predicted)

        if interval is None and uncertainty:
            interval = (max(0.0, uncertainty["lower_95"]), max(0.0, uncertainty["upper_95"]))

        return interval

    def _anomaly_going_on(self, junction_id, result, observation) -> str | None:
        if observation:
            return observation["anomalyType"]

        # The same reading again (redelivery): it has no observation of its
        # own, but what was known about its hour still holds.
        previous = self._forecasts.get(junction_id)

        if previous and previous["target_timestamp"] == result["target_timestamp"]:
            return previous["made_after_anomaly"]

        return None

    def _assess_observation(self, reading):
        """
        Returns the observation part of the event and the detector's own
        verdict, which is what the calibration is updated with.
        """
        forecast = self._forecasts.get(reading.junction_id)

        if forecast is None or forecast["target_timestamp"] != reading.reading_timestamp:
            return None, None

        interval = forecast.get("interval") or (None, None)
        uncertainty = forecast.get("uncertainty") or {}
        expected = max(0.0, forecast["next_prediction"])

        # The verdict as the detector gave it goes to commit(): a reading it
        # flagged stays out of the calibration even when the rule below does
        # not report it, because its forecast was made from the jam.
        assessment = self._detector_of(forecast).assess(
            reading.junction_id, reading.vehicles, expected, uncertainty.get("std"),
        )
        anomaly_type = assessment.anomaly_type

        # A forecast made right after a jam expects the jam to go on. Traffic
        # going back to normal then looks like a DROP (and the other way round
        # after a DROP); that is the end of the anomaly, not a new one.
        previous_anomaly = forecast.get("made_after_anomaly")

        if anomaly_type and previous_anomaly and anomaly_type != previous_anomaly:
            anomaly_type = None

        observation = {
            "timestamp": to_java_instant(reading.reading_timestamp),
            "vehicles": float(reading.vehicles),
            "expectedVehicles": expected,
            "lowerBoundVehicles": interval[0],
            "upperBoundVehicles": interval[1],
            "anomaly": anomaly_type is not None,
            "anomalyType": anomaly_type,
            "anomalyScore": round(assessment.score, 3),
            "pValue": None if assessment.p_value is None else round(assessment.p_value, 6),
            "detector": assessment.detector,
        }

        return observation, assessment
