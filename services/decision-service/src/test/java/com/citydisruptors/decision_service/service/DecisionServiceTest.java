package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.config.kafka.events.AlertCreatedEvent;
import com.citydisruptors.decision_service.config.kafka.events.PredictedReading;
import com.citydisruptors.decision_service.config.kafka.events.PredictionGeneratedEvent;
import com.citydisruptors.decision_service.config.kafka.producers.AlertProducer;
import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.DecisionResult;
import com.citydisruptors.decision_service.entity.RiskLevel;
import com.citydisruptors.decision_service.repository.DecisionRepository;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.kafka.KafkaException;
import org.springframework.kafka.support.serializer.JsonDeserializer;
import org.springframework.test.util.ReflectionTestUtils;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Locale;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.*;

class DecisionServiceTest {

    @Test
    void shouldCreateAlertForHighRiskPrediction() {
        DecisionRepository repository = mock(DecisionRepository.class);
        AlertProducer producer = mock(AlertProducer.class);

        when(repository.findByPredictionId(anyString())).thenReturn(Optional.empty());
        when(repository.save(any(Decision.class))).thenAnswer(invocation -> invocation.getArgument(0));

        DecisionService service = createService(repository, producer);

        PredictionGeneratedEvent event = predictionBatch(
                "batch-1",
                "MAC000008",
                new PredictedReading(
                        Instant.parse("2026-06-08T22:00:00Z"),
                        2.0,
                        0.9,
                        1.7,
                        2.2
                )
        );

        List<Decision> decisions = service.evaluatePrediction(event);

        assertThat(decisions).hasSize(1);

        Decision decision = decisions.getFirst();

        assertThat(decision.getRiskLevel()).isEqualTo(RiskLevel.HIGH);
        assertThat(decision.getDecisionResult()).isEqualTo(DecisionResult.ALERT_CREATED);
        assertThat(decision.getAlertId()).isNotNull();

        verify(producer).publish(any(AlertCreatedEvent.class));
    }

    @Test
    void shouldNotCreateAlertForLowRiskPrediction() {
        DecisionRepository repository = mock(DecisionRepository.class);
        AlertProducer producer = mock(AlertProducer.class);

        when(repository.findByPredictionId(anyString())).thenReturn(Optional.empty());
        when(repository.save(any(Decision.class))).thenAnswer(invocation -> invocation.getArgument(0));

        DecisionService service = createService(repository, producer);

        PredictionGeneratedEvent event = predictionBatch(
                "batch-2",
                "MAC000008",
                new PredictedReading(
                        Instant.parse("2026-06-08T22:00:00Z"),
                        0.5,
                        0.8,
                        0.3,
                        0.8
                )
        );

        List<Decision> decisions = service.evaluatePrediction(event);

        assertThat(decisions).hasSize(1);

        Decision decision = decisions.getFirst();

        assertThat(decision.getRiskLevel()).isEqualTo(RiskLevel.LOW);
        assertThat(decision.getDecisionResult()).isEqualTo(DecisionResult.NO_ALERT);
        assertThat(decision.getAlertId()).isNull();

        verify(producer, never()).publish(any());
    }

    @Test
    void shouldSkipDuplicatePrediction() {
        DecisionRepository repository = mock(DecisionRepository.class);
        AlertProducer producer = mock(AlertProducer.class);

        Decision existing = mock(Decision.class);

        when(repository.findByPredictionId(anyString())).thenReturn(Optional.of(existing));

        DecisionService service = createService(repository, producer);

        PredictionGeneratedEvent event = predictionBatch(
                "batch-3",
                "MAC000008",
                new PredictedReading(
                        Instant.parse("2026-06-08T22:00:00Z"),
                        4.2,
                        0.91,
                        3.5,
                        5.1
                )
        );

        List<Decision> result = service.evaluatePrediction(event);

        assertThat(result).hasSize(1);
        assertThat(result.getFirst()).isSameAs(existing);

        verify(repository, never()).save(any());
        verify(producer, never()).publish(any());
    }

    // ---------------------------------------------------------------
    // Relative rule: prediction against the household's typical value
    // ---------------------------------------------------------------
    private static final Instant TEN_PM = Instant.parse("2026-06-08T22:00:00Z");

    private final DecisionRepository repository = acceptingRepository();
    private final AlertProducer producer = mock(AlertProducer.class);
    private final DecisionService service = createService(repository, producer);

    @Test
    void predictionTwiceTheTypicalValueIsHighEvenBelowTheAbsoluteThresholds() {
        Decision decision = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        assertThat(decision.getRiskLevel()).isEqualTo(RiskLevel.HIGH);
        assertThat(decision.getDecisionResult()).isEqualTo(DecisionResult.ALERT_CREATED);
        assertThat(decision.getRiskScore()).isGreaterThanOrEqualTo(0.65).isLessThan(0.85);

        AlertCreatedEvent alert = publishedAlert();
        assertThat(alert.severity()).isEqualTo("HIGH");
        assertThat(alert.riskScore()).isEqualTo(decision.getRiskScore());
        assertThat(alert.message()).contains("2.5 times the 0.400 kWh this household typically uses");
    }

    @Test
    void predictionThreeTimesTheTypicalValueIsCritical() {
        Decision decision = evaluate("MAC000008", TEN_PM, relative(1.1, 0.3, 7));

        assertThat(decision.getRiskLevel()).isEqualTo(RiskLevel.CRITICAL);
        assertThat(decision.getRiskScore()).isGreaterThanOrEqualTo(0.85);
        assertThat(publishedAlert().severity()).isEqualTo("CRITICAL");
    }

    @ParameterizedTest(name = "predicted={0} typical={1} samples={2}")
    @CsvSource(value = {
            "1.0, 0.4, 6",      // too few readings behind the typical value
            "0.99, 0.1, 30",    // below the floor: a small consumer
            "1.1, 0.56, 30",    // less than twice the typical value
            "1.0, 0.0, 30",     // nothing to compare with
            "1.0, null, 30",
            "1.0, 0.4, null",
    }, nullValues = "null")
    void relativeRuleDoesNotApply(double predicted, Double typical, Integer samples) {
        Decision decision = evaluate("MAC000008", TEN_PM, relative(predicted, typical, samples));

        assertThat(decision.getRiskLevel()).isEqualTo(RiskLevel.LOW);
        assertThat(decision.getDecisionResult()).isEqualTo(DecisionResult.NO_ALERT);
        verify(producer, never()).publish(any());
    }

    @Test
    void finalLevelIsTheHigherOfTheTwoRules() {
        // absolute rule: CRITICAL (2.6 kWh); relative rule: HIGH (2.2 times 1.2 kWh)
        Decision absoluteWins = evaluate("MAC000008", TEN_PM, relative(2.6, 1.2, 30));
        assertThat(absoluteWins.getRiskLevel()).isEqualTo(RiskLevel.CRITICAL);
        assertThat(publishedAlert().message()).doesNotContain("typically");

        // absolute rule: HIGH (1.9 kWh); relative rule: CRITICAL (3.8 times 0.5 kWh)
        clearInvocations(producer);
        Decision relativeWins = evaluate("MAC000009", TEN_PM, relative(1.9, 0.5, 30));
        assertThat(relativeWins.getRiskLevel()).isEqualTo(RiskLevel.CRITICAL);
        assertThat(relativeWins.getRiskScore()).isGreaterThanOrEqualTo(0.85);
        assertThat(publishedAlert().message()).contains("3.8 times");
    }

    @Test
    void relativeRuleCanBeSwitchedOff() {
        ReflectionTestUtils.setField(service, "relativeEnabled", false);

        assertThat(evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10)).getRiskLevel()).isEqualTo(RiskLevel.LOW);
    }

    @Test
    void relativeAlertsOfOneHouseholdAreLimitedByTheCooldown() {
        assertThat(evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10)).getDecisionResult())
                .isEqualTo(DecisionResult.ALERT_CREATED);

        Decision withinCooldown = evaluate("MAC000008", TEN_PM.plus(Duration.ofMinutes(1410)), relative(1.0, 0.4, 10));
        assertThat(withinCooldown.getRiskLevel()).isEqualTo(RiskLevel.HIGH);
        assertThat(withinCooldown.getDecisionResult()).isEqualTo(DecisionResult.NO_ALERT);
        assertThat(withinCooldown.getAlertId()).isNull();

        assertThat(evaluate("MAC000009", TEN_PM.plus(Duration.ofHours(1)), relative(1.0, 0.4, 10)).getDecisionResult())
                .isEqualTo(DecisionResult.ALERT_CREATED);
        assertThat(evaluate("MAC000008", TEN_PM.plus(Duration.ofHours(24)), relative(1.0, 0.4, 10)).getDecisionResult())
                .isEqualTo(DecisionResult.ALERT_CREATED);

        verify(producer, times(3)).publish(any(AlertCreatedEvent.class));
    }

    @Test
    void cooldownDoesNotHoldBackAlertsOfTheAbsoluteRule() {
        evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        Decision absolute = evaluate("MAC000008", TEN_PM.plus(Duration.ofMinutes(30)), relative(2.0, 0.4, 10));

        assertThat(absolute.getRiskLevel()).isEqualTo(RiskLevel.CRITICAL);
        assertThat(absolute.getDecisionResult()).isEqualTo(DecisionResult.ALERT_CREATED);
    }

    @Test
    void cooldownStartsOnlyWhenTheAlertWasPublished() {
        doThrow(new KafkaException("broker down")).when(producer).publish(any(AlertCreatedEvent.class));
        assertThatThrownBy(() -> evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10)))
                .isInstanceOf(KafkaException.class);

        doNothing().when(producer).publish(any(AlertCreatedEvent.class));
        Decision retried = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        assertThat(retried.getDecisionResult()).isEqualTo(DecisionResult.ALERT_CREATED);
    }

    @Test
    void sameHalfHourEvaluatedAgainBeforeItsDecisionWasStoredGetsTheSameAlert() {
        // the alert went out, the transaction did not commit: the repository still knows nothing
        Decision first = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));
        Decision again = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        assertThat(again.getDecisionResult()).isEqualTo(DecisionResult.ALERT_CREATED);
        assertThat(again.getAlertId()).isEqualTo(first.getAlertId());
    }

    @Test
    void storedDecisionOfARedeliveredPredictionIsReturnedWithoutASecondAlert() {
        Decision first = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));
        when(repository.findByPredictionId(first.getPredictionId())).thenReturn(Optional.of(first));

        Decision redelivered = evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        assertThat(redelivered).isSameAs(first);
        verify(producer, times(1)).publish(any(AlertCreatedEvent.class));
    }

    // ---------------------------------------------------------------
    // Explanation: every alert says how the prediction compares with
    // the household's typical value, when there is one worth comparing
    // ---------------------------------------------------------------
    @ParameterizedTest(name = "predicted={0} typical={1} -> {2}")
    @CsvSource({
            "2.0, 1.11,  80 % above the typical 1.11 kWh for this time of day",
            "1.9, 1.896, about the typical 1.90 kWh for this time of day",
            "2.0, 3.0,   33 % below the typical 3.00 kWh for this time of day",
            "2.6, 5.2,   50 % below the typical 5.20 kWh for this time of day",
            "2.6, 1.32,  97 % above the typical 1.32 kWh for this time of day",
            "2.6, 1.3,   2.0 times the typical 1.30 kWh for this time of day",
            "2.6, 0.05,  52.0 times the typical 0.05 kWh for this time of day",
    })
    void alertOfTheAbsoluteRuleSaysHowThePredictionComparesWithTheTypicalValue(
            double predicted, double typical, String comparison
    ) {
        evaluate("MAC000008", TEN_PM, relative(predicted, typical, 7));

        assertThat(publishedAlert().message())
                .startsWith("Detected ")
                .contains("Predicted kWh: " + predicted + ", confidence: null, range: [null, null], risk score: ")
                .endsWith(". That is " + comparison);
    }

    @ParameterizedTest(name = "typical={0} samples={1}")
    @CsvSource(value = {
            "null, 30",     // the AI service has no typical value yet
            "1.3, null",
            "1.3, 6",       // too few readings behind the typical value
            "0.0, 30",      // nothing to compare with
            "0.004, 30",    // next to nothing: a percentage of it says nothing
    }, nullValues = "null")
    void alertHasNoComparisonWithoutATypicalValueWorthComparingWith(Double typical, Integer samples) {
        evaluate("MAC000008", TEN_PM, relative(2.6, typical, samples));

        assertThat(publishedAlert().message())
                .doesNotContain("typical")
                .matches("Detected CRITICAL electricity consumption risk for household MAC000008\\. "
                        + "Predicted kWh: 2\\.6, confidence: null, range: \\[null, null], risk score: [0-9.]+");
    }

    @Test
    void alertRaisedByTheRelativeRuleKeepsItsOwnComparisonAndGetsNoSecondOne() {
        evaluate("MAC000008", TEN_PM, relative(1.0, 0.4, 10));

        assertThat(publishedAlert().message())
                .endsWith(". That is 2.5 times the 0.400 kWh this household typically uses in that half hour")
                .doesNotContain("for this time of day");
    }

    @Test
    void comparisonDoesNotDependOnTheRelativeRuleOrTheLocale() {
        ReflectionTestUtils.setField(service, "relativeEnabled", false);
        Locale previous = Locale.getDefault();
        Locale.setDefault(Locale.forLanguageTag("pl-PL"));

        try {
            evaluate("MAC000008", TEN_PM, relative(2.6, 0.4, 10));
        } finally {
            Locale.setDefault(previous);
        }

        assertThat(publishedAlert().message()).endsWith(". That is 6.5 times the typical 0.40 kWh for this time of day");
    }

    @Test
    void parsesThePredictionPublishedByTheAiServiceWithAndWithoutTheTypicalValue() {
        String json = """
                {"predictionBatchId": "b-1", "source": "ai-service", "householdId": "MAC000008",
                 "generatedAt": "2026-06-08T21:00:00.123456Z", "modelType": "xgboost", "modelVersion": "v1",
                 "predictions": [{"targetTimestamp": "2026-06-08T22:00:00Z", "predictedKwh": 1.0, "confidence": null,
                                  "lowerBoundKwh": null, "upperBoundKwh": null,
                                  "typicalKwh": 0.4, "typicalSamples": 12, "futureField": 1}]}
                """;

        try (JsonDeserializer<PredictionGeneratedEvent> deserializer = new JsonDeserializer<>(PredictionGeneratedEvent.class)) {
            PredictedReading withTypical = deserializer
                    .deserialize("predictions.generated", json.getBytes(StandardCharsets.UTF_8))
                    .predictions().getFirst();
            PredictedReading withoutTypical = deserializer
                    .deserialize("predictions.generated",
                            json.replace("\"typicalKwh\": 0.4, \"typicalSamples\": 12, ", "").getBytes(StandardCharsets.UTF_8))
                    .predictions().getFirst();

            assertThat(withTypical.typicalKwh()).isEqualTo(0.4);
            assertThat(withTypical.typicalSamples()).isEqualTo(12);
            assertThat(withoutTypical.typicalKwh()).isNull();
            assertThat(withoutTypical.typicalSamples()).isNull();
            assertThat(withoutTypical.predictedKwh()).isEqualTo(1.0);
        }
    }

    private static PredictedReading relative(double predictedKwh, Double typicalKwh, Integer typicalSamples) {
        return new PredictedReading(TEN_PM, predictedKwh, null, null, null, typicalKwh, typicalSamples);
    }

    private Decision evaluate(String householdId, Instant targetTimestamp, PredictedReading reading) {
        PredictedReading atTarget = new PredictedReading(
                targetTimestamp, reading.predictedKwh(), reading.confidence(), reading.lowerBoundKwh(),
                reading.upperBoundKwh(), reading.typicalKwh(), reading.typicalSamples());

        return service.evaluatePrediction(predictionBatch("batch-" + householdId + targetTimestamp, householdId, atTarget))
                .getFirst();
    }

    private AlertCreatedEvent publishedAlert() {
        var captor = org.mockito.ArgumentCaptor.forClass(AlertCreatedEvent.class);
        verify(producer).publish(captor.capture());
        return captor.getValue();
    }

    private static DecisionRepository acceptingRepository() {
        DecisionRepository repository = mock(DecisionRepository.class);

        when(repository.findByPredictionId(anyString())).thenReturn(Optional.empty());
        when(repository.save(any(Decision.class))).thenAnswer(invocation -> invocation.getArgument(0));

        return repository;
    }

    private DecisionService createService(DecisionRepository repository, AlertProducer producer) {
        DecisionService service = new DecisionService(repository, producer, new SimpleMeterRegistry());

        // @Value thresholds are not injected outside Spring, so apply the defaults explicitly
        ReflectionTestUtils.setField(service, "mediumKwh", 1.2);
        ReflectionTestUtils.setField(service, "highKwh", 1.8);
        ReflectionTestUtils.setField(service, "criticalKwh", 2.5);
        ReflectionTestUtils.setField(service, "highRiskScore", 0.65);
        ReflectionTestUtils.setField(service, "criticalRiskScore", 0.85);

        // The relative-rule tests use a floor and a cooldown of their own, so that
        // retuning the defaults does not rewrite them.
        ReflectionTestUtils.setField(service, "relativeFloorKwh", 1.0);
        ReflectionTestUtils.setField(service, "relativeCooldown", Duration.ofHours(24));

        return service;
    }

    private PredictionGeneratedEvent predictionBatch(
            String batchId,
            String householdId,
            PredictedReading reading
    ) {
        return new PredictionGeneratedEvent(
                batchId,
                "ai-service",
                householdId,
                Instant.parse("2026-06-08T21:00:00Z"),
                "ngboost",
                "v1",
                List.of(reading)
        );
    }
}