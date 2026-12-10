package com.citydisruptors.decision_service.config.kafka.events;

import java.time.Instant;

/**
 * One predicted half hour. typicalKwh is what the household usually uses in that
 * half hour of the day and typicalSamples the number of readings behind it; both
 * are null when the producer does not know them.
 */
public record PredictedReading(
        Instant targetTimestamp,
        Double predictedKwh,
        Double confidence,
        Double lowerBoundKwh,
        Double upperBoundKwh,
        Double typicalKwh,
        Integer typicalSamples
) {
    public PredictedReading(
            Instant targetTimestamp,
            Double predictedKwh,
            Double confidence,
            Double lowerBoundKwh,
            Double upperBoundKwh
    ) {
        this(targetTimestamp, predictedKwh, confidence, lowerBoundKwh, upperBoundKwh, null, null);
    }
}
