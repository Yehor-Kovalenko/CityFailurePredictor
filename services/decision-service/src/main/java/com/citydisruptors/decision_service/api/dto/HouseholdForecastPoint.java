package com.citydisruptors.decision_service.api.dto;

import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.RiskLevel;

import java.time.Instant;

public record HouseholdForecastPoint(
        Instant targetTimestamp,
        Double predictedKwh,
        Double lowerBoundKwh,
        Double upperBoundKwh,
        Double confidence,
        RiskLevel riskLevel,
        String modelType,
        String modelVersion
) {
    public static HouseholdForecastPoint from(Decision decision) {
        return new HouseholdForecastPoint(
                decision.getTargetTimestamp(),
                decision.getPredictedKwh(),
                decision.getLowerBoundKwh(),
                decision.getUpperBoundKwh(),
                decision.getConfidence(),
                decision.getRiskLevel(),
                decision.getModelType(),
                decision.getModelVersion()
        );
    }
}
