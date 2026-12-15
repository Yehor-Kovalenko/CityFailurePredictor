from datetime import datetime, timezone, timedelta


def to_java_instant(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class PredictionEventMapper:

    @staticmethod
    def from_energy_result(reading, inference_result: dict, typical: tuple | None = None) -> dict:
        """typical: (kWh, number of readings) the household usually has in the predicted half hour."""

        # Consumption cannot be negative and the decision service rejects such events.
        predicted_kwh = max(0.0, float(inference_result["next_prediction"]))

        uncertainty = inference_result.get("uncertainty")

        if uncertainty:
            confidence = 0.95
            lower_bound = max(0.0, float(uncertainty["lower_95"]))
            upper_bound = max(0.0, float(uncertainty["upper_95"]))
        else:
            confidence = None
            lower_bound = None
            upper_bound = None

        return {
            "predictionBatchId": reading.event_id,
            "source": "ai-service",
            "householdId": reading.household_id,
            "generatedAt": to_java_instant(datetime.now(timezone.utc)),
            "modelType": inference_result["model_type"],
            "modelVersion": inference_result.get("model_version", "unknown"),
            "predictions": [
                {
                    "targetTimestamp": to_java_instant(
                        reading.reading_timestamp + timedelta(minutes=30)
                    ),
                    "predictedKwh": predicted_kwh,
                    "confidence": confidence,
                    "lowerBoundKwh": lower_bound,
                    "upperBoundKwh": upper_bound,
                    "typicalKwh": typical[0] if typical else None,
                    "typicalSamples": typical[1] if typical else None,
                }
            ]
        }

    @staticmethod
    def from_traffic_result(
            reading,
            inference_result: dict,
            observation: dict | None,
            congestion: dict,
            interval: tuple[float, float] | None = None,
            junction_location: dict | None = None,
    ) -> dict:
        """
        observation: how the reading compares with the forecast made for its
        hour (None when there was no such forecast); congestion: threshold and
        verdict for the forecast hour; interval: 95 % bounds of the forecast,
        by default the ones the model reports.
        """

        uncertainty = inference_result.get("uncertainty")

        if interval is None and uncertainty:
            interval = (max(0.0, float(uncertainty["lower_95"])), max(0.0, float(uncertainty["upper_95"])))

        return {
            "predictionBatchId": reading.event_id,
            "source": "ai-service",
            "junctionId": reading.junction_id,
            "generatedAt": to_java_instant(datetime.now(timezone.utc)),
            "modelType": inference_result["model_type"],
            "modelVersion": inference_result.get("model_version", "unknown"),
            "observation": observation,
            "predictions": [
                {
                    "targetTimestamp": to_java_instant(inference_result["target_timestamp"]),
                    "predictedVehicles": max(0.0, float(inference_result["next_prediction"])),
                    "confidence": 0.95 if interval else None,
                    "lowerBoundVehicles": float(interval[0]) if interval else None,
                    "upperBoundVehicles": float(interval[1]) if interval else None,
                    "congestionThreshold": congestion["threshold"],
                    "congestionExpected": congestion["expected"],
                    "junctionLocation": junction_location,
                }
            ]
        }
