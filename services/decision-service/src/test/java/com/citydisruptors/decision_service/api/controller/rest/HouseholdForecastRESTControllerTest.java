package com.citydisruptors.decision_service.api.controller.rest;

import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.DecisionResult;
import com.citydisruptors.decision_service.entity.RiskLevel;
import com.citydisruptors.decision_service.repository.DecisionRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.context.WebApplicationContext;

import java.time.Instant;
import java.util.UUID;

import static org.hamcrest.Matchers.contains;
import static org.hamcrest.Matchers.hasSize;
import static org.hamcrest.Matchers.nullValue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * Runs against the H2 schema built by the Flyway migrations, so it also covers
 * the repository queries (ordering, limit and the household list).
 */
@SpringBootTest(properties = {
        "logging.config=classpath:logback-test.xml"
})
@ActiveProfiles("test")
@Transactional
class HouseholdForecastRESTControllerTest {

    private static final Instant T0 = Instant.parse("2026-06-08T22:00:00Z");
    private static final String HOUSEHOLD = "FCT000008";

    @Autowired
    private WebApplicationContext context;

    @Autowired
    private DecisionRepository repository;

    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.webAppContextSetup(context).build();
    }

    @Test
    void returnsTheLatestDecisionsOrderedByTargetTimestampOldestFirst() throws Exception {
        // Created in the opposite order to their targets: ordering must not follow created_at.
        save(HOUSEHOLD, T0.plusSeconds(3600), T0, 3.0);
        save(HOUSEHOLD, T0.plusSeconds(1800), T0.plusSeconds(10), 2.0);
        save(HOUSEHOLD, T0, T0.plusSeconds(20), 1.0);
        save("FCT000009", T0.plusSeconds(7200), T0, 9.0);

        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD).param("limit", "2"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(2)))
                .andExpect(jsonPath("$[*].predictedKwh", contains(2.0, 3.0)))
                .andExpect(jsonPath("$[0].targetTimestamp").value("2026-06-08T22:30:00Z"))
                .andExpect(jsonPath("$[1].targetTimestamp").value("2026-06-08T23:00:00Z"));
    }

    @Test
    void mapsEveryFieldOfAForecastPoint() throws Exception {
        repository.save(new Decision(
                UUID.randomUUID(), UUID.randomUUID().toString(), "batch", HOUSEHOLD, T0, T0.plusSeconds(1800),
                2.1, 0.95, 1.7, 2.6, 0.7, RiskLevel.HIGH, DecisionResult.ALERT_CREATED, "alert-1",
                "ngboost", "2026.06", T0
        ));
        save(HOUSEHOLD, T0.plusSeconds(3600), T0, 0.4);

        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(2)))
                .andExpect(jsonPath("$[0].targetTimestamp").value("2026-06-08T22:30:00Z"))
                .andExpect(jsonPath("$[0].predictedKwh").value(2.1))
                .andExpect(jsonPath("$[0].lowerBoundKwh").value(1.7))
                .andExpect(jsonPath("$[0].upperBoundKwh").value(2.6))
                .andExpect(jsonPath("$[0].confidence").value(0.95))
                .andExpect(jsonPath("$[0].riskLevel").value("HIGH"))
                .andExpect(jsonPath("$[0].modelType").value("ngboost"))
                .andExpect(jsonPath("$[0].modelVersion").value("2026.06"))
                .andExpect(jsonPath("$[1].lowerBoundKwh").value(nullValue()))
                .andExpect(jsonPath("$[1].upperBoundKwh").value(nullValue()))
                .andExpect(jsonPath("$[1].confidence").value(nullValue()))
                .andExpect(jsonPath("$[1].riskLevel").value("LOW"));
    }

    @Test
    void clampsOutOfRangeLimits() throws Exception {
        for (int i = 0; i < 3; i++) {
            save(HOUSEHOLD, T0.plusSeconds(1800L * i), T0, i);
        }

        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD).param("limit", "0"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$[*].predictedKwh", contains(2.0)));
        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD).param("limit", "-5"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(1)));
        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD)
                        .param("limit", "99999999999999999999"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(3)));
    }

    @Test
    void returnsAtMostTheMaximumNumberOfPoints() throws Exception {
        for (int i = 0; i < 505; i++) {
            save(HOUSEHOLD, T0.plusSeconds(1800L * i), T0, 0.5);
        }

        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD).param("limit", "100000"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(500)))
                .andExpect(jsonPath("$[0].targetTimestamp").value(T0.plusSeconds(1800L * 5).toString()))
                .andExpect(jsonPath("$[499].targetTimestamp").value(T0.plusSeconds(1800L * 504).toString()));
        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD))
                .andExpect(jsonPath("$", hasSize(96)));
    }

    @Test
    void rejectsALimitThatIsNotANumber() throws Exception {
        mockMvc.perform(get("/decision/households/{id}/forecast", HOUSEHOLD).param("limit", "many"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value("BAD_REQUEST"));
    }

    @Test
    void returnsAnEmptyListForAnUnknownHousehold() throws Exception {
        mockMvc.perform(get("/decision/households/{id}/forecast", "FCT-UNKNOWN"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(0)));
    }

    @Test
    void listsDistinctHouseholdIdsSortedAndFilteredByPrefix() throws Exception {
        save("FCT000020", T0, T0, 1.0);
        save("FCT000003", T0, T0, 1.0);
        save("FCT000003", T0.plusSeconds(1800), T0, 1.0);
        save("FCU000001", T0, T0, 1.0);
        save("FCT_00001", T0, T0, 1.0);
        save("FCT!00001", T0, T0, 1.0);

        // Binary order of H2; PostgreSQL orders by the collation of the database.
        mockMvc.perform(get("/decision/households").param("q", "FCT0"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", contains("FCT000003", "FCT000020")));
        mockMvc.perform(get("/decision/households/").param("q", "fct0000"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", contains("FCT000003", "FCT000020")));
        // "_", "%" and the escape character "!" are literal characters of the prefix, not wildcards.
        mockMvc.perform(get("/decision/households").param("q", "FCT_"))
                .andExpect(jsonPath("$", contains("FCT_00001")));
        mockMvc.perform(get("/decision/households").param("q", "FCT!"))
                .andExpect(jsonPath("$", contains("FCT!00001")));
        mockMvc.perform(get("/decision/households").param("q", "%"))
                .andExpect(jsonPath("$", hasSize(0)));
    }

    @Test
    void capsTheHouseholdList() throws Exception {
        for (int i = 0; i < 205; i++) {
            save("FCV%06d".formatted(i), T0, T0, 1.0);
        }

        mockMvc.perform(get("/decision/households").param("q", "FCV"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$", hasSize(200)))
                .andExpect(jsonPath("$[0]").value("FCV000000"))
                .andExpect(jsonPath("$[199]").value("FCV000199"));
    }

    private void save(String householdId, Instant target, Instant createdAt, double predictedKwh) {
        repository.save(new Decision(
                UUID.randomUUID(),
                UUID.randomUUID().toString(),
                "batch",
                householdId,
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
        ));
    }
}
