import logging
import math
from datetime import timedelta

from AI.Domain.Algorithms.typical_profile import TypicalProfile
from AI.Orchestration.forecast_monitor import ForecastMonitor
from AI.Orchestration.prediction_event_mapper import PredictionEventMapper
from AI.Orchestration.reading_history import ReadingHistory

logger = logging.getLogger(__name__)

STEP = timedelta(minutes=30)


class ElectricityPredictionPipeline:
    """Turns one electricity reading into one published prediction event."""

    def __init__(self, energy_service, producer, history: ReadingHistory | None = None, metrics=None):
        self.energy_service = energy_service
        self.producer = producer
        self.history = history or ReadingHistory(window_size=energy_service.window_size)

        raw_config = getattr(energy_service, "config", {}).get("raw", {})
        settings = raw_config.get("typical", {})
        self.typical = TypicalProfile(smoothing=settings.get("smoothing", 0.1))

        # one day of half hours per household
        self.monitor = ForecastMonitor.from_settings(
            "electricity", STEP, raw_config.get("monitoring"), metrics=metrics,
            window=48, min_pairs=24, min_entities=10,
        )

    def handle(self, request) -> None:
        reading = request.data

        self._predict_and_publish(reading)

        # Reached only when nothing above failed, so a reading whose publish
        # is retried is learned once; the profile ignores a repeated timestamp.
        self.typical.update(reading.household_id, reading.reading_timestamp, float(reading.kwh))

    def _predict_and_publish(self, reading) -> None:
        logger.info(
            "Received electricity reading household_id=%s timestamp=%s kwh=%s",
            reading.household_id,
            reading.reading_timestamp,
            reading.kwh,
        )

        window = self.history.add(
            reading.household_id,
            reading.reading_timestamp,
            float(reading.kwh),
        )

        if window is None:
            logger.info(
                "No prediction for household_id=%s history=%s required=%s",
                reading.household_id,
                self.history.size(reading.household_id),
                self.history.window_size,
            )
            return

        result = self.energy_service.predict_next(window)

        if not math.isfinite(result["next_prediction"]):
            logger.error(
                "Model returned a non-finite prediction for household_id=%s; nothing published",
                reading.household_id,
            )
            return

        published = self.monitor.forecast_to_publish(
            reading.household_id, reading.reading_timestamp, reading.kwh, result,
        )

        prediction_event = PredictionEventMapper.from_energy_result(
            reading=reading,
            inference_result=published,
            typical=self.typical.typical(reading.household_id, reading.reading_timestamp + STEP),
        )

        self.producer.publish(
            key=reading.household_id,
            event=prediction_event,
        )

        logger.info(
            "Prediction published household_id=%s predicted_kwh=%s model=%s version=%s",
            reading.household_id,
            prediction_event["predictions"][0]["predictedKwh"],
            prediction_event["modelType"],
            prediction_event["modelVersion"],
        )

        # After the publish, so a reading whose publish is retried is scored
        # once; the monitor ignores a repeated timestamp. The model is scored
        # with the value it is published with, also while the fallback is
        # published instead.
        self.monitor.observe(
            reading.household_id,
            reading.reading_timestamp,
            reading.kwh,
            max(0.0, float(result["next_prediction"])),
            fallback=published is not result,
        )
