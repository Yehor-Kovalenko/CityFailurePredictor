package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.config.kafka.events.AlertCreatedEvent;
import com.citydisruptors.decision_service.config.kafka.events.PredictedReading;
import com.citydisruptors.decision_service.config.kafka.events.PredictionGeneratedEvent;
import com.citydisruptors.decision_service.config.kafka.producers.AlertProducer;
import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.DecisionResult;
import com.citydisruptors.decision_service.entity.RiskLevel;
import com.citydisruptors.decision_service.repository.DecisionRepository;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

@Service
public class DecisionService {

    private static final double MIN_TYPICAL_KWH_TO_COMPARE = 0.01;

    private final DecisionRepository repository;
    private final AlertProducer alertProducer;

    private final Counter predictionsProcessed;
    private final Counter alertsCreated;
    private final Counter duplicatesSkipped;
    private final MeterRegistry registry;

    @Value("${app.decision.thresholds.medium-kwh:1.2}")
    private double mediumKwh;

    @Value("${app.decision.thresholds.high-kwh:1.8}")
    private double highKwh;

    @Value("${app.decision.thresholds.critical-kwh:2.5}")
    private double criticalKwh;

    @Value("${app.decision.thresholds.high-risk-score:0.65}")
    private double highRiskScore;

    @Value("${app.decision.thresholds.critical-risk-score:0.85}")
    private double criticalRiskScore;

    // Relative rule: the prediction compared with what this household typically
    // uses in that half hour of the day. The floor is set from the alert volumes in
    // AI/Evaluation/ELECTRICITY_ALERT_REPORT.md: lower floors multiply the alerts.
    @Value("${app.decision.relative.enabled:true}")
    private boolean relativeEnabled = true;

    @Value("${app.decision.relative.min-samples:7}")
    private int relativeMinSamples = 7;

    @Value("${app.decision.relative.high-ratio:2.0}")
    private double relativeHighRatio = 2.0;

    @Value("${app.decision.relative.critical-ratio:3.0}")
    private double relativeCriticalRatio = 3.0;

    @Value("${app.decision.relative.floor-kwh:1.5}")
    private double relativeFloorKwh = 1.5;

    @Value("${app.decision.relative.cooldown:PT6H}")
    private Duration relativeCooldown = Duration.ofHours(6);

    // household -> target time of the last alert that only the relative rule raised
    private final Map<String, Instant> lastRelativeAlert = new ConcurrentHashMap<>();

    public DecisionService(
            DecisionRepository repository,
            AlertProducer alertProducer,
            MeterRegistry registry
    ) {
        this.repository = repository;
        this.alertProducer = alertProducer;

        this.predictionsProcessed = registry.counter("decision.predictions.processed");
        this.alertsCreated = registry.counter("decision.alerts.created");
        this.duplicatesSkipped = registry.counter("decision.predictions.duplicates.skipped");
        this.registry = registry;
    }

    @Transactional
    public List<Decision> evaluatePrediction(PredictionGeneratedEvent batch) {
        validateBatch(batch);

        return batch.predictions()
                .stream()
                .map(reading -> evaluateSinglePrediction(batch, reading))
                .toList();
    }

    @Transactional(readOnly = true)
    public List<Decision> getDecisions() {
        return repository.findAll();
    }

    private Decision evaluateSinglePrediction(PredictionGeneratedEvent batch, PredictedReading reading) {
        String predictionId = buildPredictionId(batch, reading);

        var existing = repository.findByPredictionId(predictionId);
        if (existing.isPresent()) {
            duplicatesSkipped.increment();
            return existing.get();
        }

        double riskScore = calculateRiskScore(reading);
        RiskLevel absoluteLevel = calculateRiskLevel(riskScore, reading.predictedKwh(), reading.upperBoundKwh());
        RiskLevel relativeLevel = calculateRelativeLevel(reading);
        boolean raisedByRelativeRule = relativeLevel.compareTo(absoluteLevel) > 0;
        RiskLevel riskLevel = raisedByRelativeRule ? relativeLevel : absoluteLevel;

        if (raisedByRelativeRule) {
            // The score has to tell the same story as the level it is stored with.
            riskScore = Math.max(riskScore, relativeLevel == RiskLevel.CRITICAL ? criticalRiskScore : highRiskScore);
        }

        registry.counter(
                "decision.risk.level.total",
                "level", riskLevel.name()
        ).increment();

        boolean onlyRelativeRule = isAlertLevel(riskLevel) && !isAlertLevel(absoluteLevel);
        boolean coolingDown = onlyRelativeRule && isCoolingDown(batch.householdId(), reading.targetTimestamp());
        boolean shouldCreateAlert = isAlertLevel(riskLevel) && !coolingDown;

        if (coolingDown) {
            registry.counter("decision.alerts.suppressed", "reason", "relative-cooldown").increment();
        }

        AlertCreatedEvent alert = null;

        if (shouldCreateAlert) {
            alert = AlertCreatedEvent.fromPrediction(
                    predictionId,
                    batch,
                    reading,
                    riskLevel.name(),
                    riskScore,
                    buildAlertMessage(batch, reading, riskLevel, riskScore, raisedByRelativeRule)
            );
        }

        Decision decision = new Decision(
                UUID.randomUUID(),
                predictionId,
                batch.predictionBatchId(),
                batch.householdId(),
                batch.generatedAt(),
                reading.targetTimestamp(),
                reading.predictedKwh(),
                reading.confidence(),
                reading.lowerBoundKwh(),
                reading.upperBoundKwh(),
                riskScore,
                riskLevel,
                shouldCreateAlert ? DecisionResult.ALERT_CREATED : DecisionResult.NO_ALERT,
                alert == null ? null : alert.alertId(),
                batch.modelType(),
                batch.modelVersion(),
                Instant.now()
        );

        Decision saved = repository.save(decision);
        predictionsProcessed.increment();

        if (alert != null) {
            alertProducer.publish(alert);
            alertsCreated.increment();

            // Only after the alert is out, so a failed publish is retried in full.
            if (onlyRelativeRule) {
                lastRelativeAlert.put(batch.householdId(), reading.targetTimestamp());
            }
        }

        return saved;
    }

    private static boolean isAlertLevel(RiskLevel level) {
        return level == RiskLevel.HIGH || level == RiskLevel.CRITICAL;
    }

    /**
     * HIGH or CRITICAL when the prediction is a multiple of the household's typical
     * consumption for that half hour; LOW when the rule does not apply: no typical
     * value yet, too few readings behind it, or a prediction below the floor (a
     * household that uses next to nothing doubles its consumption all the time).
     */
    private RiskLevel calculateRelativeLevel(PredictedReading reading) {
        Double typical = reading.typicalKwh();
        Integer samples = reading.typicalSamples();

        if (!relativeEnabled || typical == null || typical <= 0 || samples == null || samples < relativeMinSamples
                || reading.predictedKwh() < relativeFloorKwh) {
            return RiskLevel.LOW;
        }

        double ratio = reading.predictedKwh() / typical;

        if (ratio >= relativeCriticalRatio) {
            return RiskLevel.CRITICAL;
        }

        return ratio >= relativeHighRatio ? RiskLevel.HIGH : RiskLevel.LOW;
    }

    /**
     * One alert of the relative rule per household and cooldown, measured between the
     * predicted half hours and not on the clock: a replay runs faster than real time.
     * The half hour that was alerted last is not cooling down, so its redelivery
     * produces the same alert again instead of a decision without one.
     */
    private boolean isCoolingDown(String householdId, Instant targetTimestamp) {
        Instant last = lastRelativeAlert.get(householdId);

        return last != null
                && !last.equals(targetTimestamp)
                && Duration.between(last, targetTimestamp).abs().compareTo(relativeCooldown) < 0;
    }

    private String buildPredictionId(PredictionGeneratedEvent batch, PredictedReading reading) {
        String idBase = batch.predictionBatchId() + ":" + batch.householdId() + ":" + reading.targetTimestamp();
        return UUID.nameUUIDFromBytes(idBase.getBytes()).toString();
    }

    private double calculateRiskScore(PredictedReading reading) {
        double predicted = reading.predictedKwh() == null ? 0.0 : reading.predictedKwh();
        double upper = reading.upperBoundKwh() == null ? predicted : reading.upperBoundKwh();

        double score = 0.10;

        if (predicted >= criticalKwh) score += 0.75;
        else if (predicted >= highKwh) score += 0.55;
        else if (predicted >= mediumKwh) score += 0.35;
        else score += 0.10;

        if (upper >= criticalKwh) score += 0.20;
        else if (upper >= highKwh) score += 0.15;
        else if (upper >= mediumKwh) score += 0.05;

        if (reading.confidence() != null) {
            score *= Math.max(0.5, reading.confidence());
        }

        return Math.min(score, 1.0);
    }

    private RiskLevel calculateRiskLevel(double riskScore, Double predictedKwh, Double upperBoundKwh) {
        double predicted = predictedKwh == null ? 0.0 : predictedKwh;
        double upper = upperBoundKwh == null ? 0.0 : upperBoundKwh;

        if (riskScore >= criticalRiskScore || predicted >= criticalKwh || upper >= criticalKwh) {
            return RiskLevel.CRITICAL;
        }

        if (riskScore >= highRiskScore || predicted >= highKwh || upper >= highKwh) {
            return RiskLevel.HIGH;
        }

        if (predicted >= mediumKwh || upper >= mediumKwh) {
            return RiskLevel.MEDIUM;
        }

        return RiskLevel.LOW;
    }

    private String buildAlertMessage(
            PredictionGeneratedEvent batch,
            PredictedReading reading,
            RiskLevel riskLevel,
            double riskScore,
            boolean raisedByRelativeRule
    ) {
        String message = "Detected " + riskLevel +
                " electricity consumption risk for household " + batch.householdId() +
                ". Predicted kWh: " + reading.predictedKwh() +
                ", confidence: " + reading.confidence() +
                ", range: [" + reading.lowerBoundKwh() + ", " + reading.upperBoundKwh() + "]" +
                ", risk score: " + riskScore;

        if (!raisedByRelativeRule) {
            return message + typicalComparison(reading);
        }

        return message + String.format(
                Locale.ROOT,
                ". That is %.1f times the %.3f kWh this household typically uses in that half hour",
                reading.predictedKwh() / reading.typicalKwh(),
                reading.typicalKwh()
        );
    }

    /**
     * One more sentence for an alert of the absolute rule: how the prediction compares
     * with what this household typically uses at that time, e.g. "80 % above" or, for a
     * large consumer, "33 % below". Empty when there is no typical value, too few
     * readings behind it, or it is next to nothing and a percentage of it says nothing.
     */
    private String typicalComparison(PredictedReading reading) {
        Double typical = reading.typicalKwh();
        Integer samples = reading.typicalSamples();

        if (typical == null || typical < MIN_TYPICAL_KWH_TO_COMPARE || samples == null || samples < relativeMinSamples) {
            return "";
        }

        double ratio = reading.predictedKwh() / typical;
        long percent = Math.round(Math.abs(ratio - 1) * 100);
        String comparison;

        if (ratio >= 2) {
            comparison = String.format(Locale.ROOT, "%.1f times", ratio);
        } else if (percent == 0) {
            comparison = "about";
        } else {
            comparison = String.format(Locale.ROOT, "%d %% %s", percent, ratio > 1 ? "above" : "below");
        }

        return String.format(Locale.ROOT, ". That is %s the typical %.2f kWh for this time of day", comparison, typical);
    }

    private void validateBatch(PredictionGeneratedEvent batch) {
        if (batch.predictionBatchId() == null || batch.predictionBatchId().isBlank()) {
            throw new IllegalArgumentException("predictionBatchId is required");
        }

        if (batch.householdId() == null || batch.householdId().isBlank()) {
            throw new IllegalArgumentException("householdId is required");
        }

        if (batch.generatedAt() == null) {
            throw new IllegalArgumentException("generatedAt is required");
        }

        if (batch.predictions() == null || batch.predictions().isEmpty()) {
            throw new IllegalArgumentException("predictions list cannot be empty");
        }

        for (PredictedReading reading : batch.predictions()) {
            if (reading.targetTimestamp() == null) {
                throw new IllegalArgumentException("targetTimestamp is required");
            }

            if (reading.predictedKwh() == null || reading.predictedKwh() < 0) {
                throw new IllegalArgumentException("predictedKwh must be non-negative");
            }

            if (reading.confidence() != null && (reading.confidence() < 0 || reading.confidence() > 1)) {
                throw new IllegalArgumentException("confidence must be between 0 and 1");
            }
        }
    }
}
