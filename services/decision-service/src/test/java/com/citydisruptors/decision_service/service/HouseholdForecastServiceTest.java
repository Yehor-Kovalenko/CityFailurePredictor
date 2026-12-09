package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.DecisionResult;
import com.citydisruptors.decision_service.entity.RiskLevel;
import com.citydisruptors.decision_service.repository.DecisionRepository;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.mockito.ArgumentCaptor;
import org.springframework.data.domain.Pageable;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class HouseholdForecastServiceTest {

    private static final Instant T0 = Instant.parse("2026-06-08T22:00:00Z");

    private final DecisionRepository repository = mock(DecisionRepository.class);
    private final HouseholdForecastService service = new HouseholdForecastService(repository);

    @ParameterizedTest
    @CsvSource({"96, 96", "1, 1", "500, 500", "0, 1", "-7, 1", "501, 500", "2147483647, 500"})
    void clampsTheLimitInsteadOfRejectingIt(int requested, int expectedPageSize) {
        when(repository.findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(anyString(), any()))
                .thenReturn(List.of());

        service.latestForecast("MAC000008", requested);

        ArgumentCaptor<Pageable> pageable = ArgumentCaptor.forClass(Pageable.class);
        verify(repository).findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(eq("MAC000008"), pageable.capture());
        assertThat(pageable.getValue().getPageNumber()).isZero();
        assertThat(pageable.getValue().getPageSize()).isEqualTo(expectedPageSize);
        verify(repository, never()).findAll();
    }

    @Test
    void returnsTheNewestRowsOldestFirst() {
        when(repository.findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(anyString(), any()))
                .thenReturn(List.of(
                        decision(T0.plusSeconds(3600), T0, 3.0),
                        decision(T0.plusSeconds(1800), T0, 2.0),
                        decision(T0, T0, 1.0)
                ));

        List<Decision> forecast = service.latestForecast("MAC000008", 96);

        assertThat(forecast).extracting(Decision::getPredictedKwh).containsExactly(1.0, 2.0, 3.0);
    }

    @Test
    void keepsOnlyTheMostRecentDecisionForATargetTimestamp() {
        when(repository.findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(anyString(), any()))
                .thenReturn(List.of(
                        decision(T0.plusSeconds(1800), T0.plusSeconds(60), 2.5),
                        decision(T0.plusSeconds(1800), T0, 2.0),
                        decision(T0, T0, 1.0)
                ));

        List<Decision> forecast = service.latestForecast("MAC000008", 96);

        assertThat(forecast).extracting(Decision::getPredictedKwh).containsExactly(1.0, 2.5);
    }

    @ParameterizedTest
    @CsvSource(value = {
            "NULL | ''",
            "'' | ''",
            "'  ' | ''",
            "MAC | MAC",
            "' MAC00 ' | MAC00"
    }, delimiter = '|', nullValues = "NULL")
    void asksForOneCappedPageOfHouseholdsWithTheTrimmedPrefix(String query, String expectedPrefix) {
        when(repository.findHouseholdIdsByPrefix(anyString(), any())).thenReturn(List.of("MAC000002"));

        assertThat(service.findHouseholdIds(query)).containsExactly("MAC000002");

        ArgumentCaptor<Pageable> pageable = ArgumentCaptor.forClass(Pageable.class);
        verify(repository).findHouseholdIdsByPrefix(eq(expectedPrefix), pageable.capture());
        assertThat(pageable.getValue().getPageNumber()).isZero();
        assertThat(pageable.getValue().getPageSize()).isEqualTo(HouseholdForecastService.MAX_HOUSEHOLDS);
    }

    private static Decision decision(Instant target, Instant createdAt, double predictedKwh) {
        return new Decision(
                UUID.randomUUID(),
                UUID.randomUUID().toString(),
                "batch",
                "MAC000008",
                createdAt,
                target,
                predictedKwh,
                null,
                null,
                null,
                0.2,
                RiskLevel.LOW,
                DecisionResult.NO_ALERT,
                null,
                "ngboost",
                "1",
                createdAt
        );
    }
}
