package com.citydisruptors.decision_service.config.incident;

import com.citydisruptors.decision_service.client.IncidentClient;
import com.citydisruptors.decision_service.service.NearbyIncidentLookup;
import feign.Retryer;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.cloud.openfeign.FeignClientFactory;
import org.springframework.context.ApplicationContext;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.io.IOException;
import java.net.ServerSocket;
import java.time.Duration;
import java.time.Instant;

import static org.assertj.core.api.Assertions.assertThat;

class IncidentLookupContextTest {

    /**
     * The real client against an incident service that accepts the connection and
     * never answers: the lookup has to give up within its timeout, without a retry.
     */
    @Nested
    @SpringBootTest(properties = {
            "logging.config=classpath:logback-test.xml",
            "spring.cloud.discovery.enabled=true",
            "app.decision.traffic.incident-lookup.timeout-ms=400",
    })
    @ActiveProfiles("test")
    class Enabled {

        private static ServerSocket silentServer;

        @DynamicPropertySource
        static void incidentServiceThatNeverAnswers(DynamicPropertyRegistry registry) throws IOException {
            silentServer = new ServerSocket(0);
            registry.add("spring.cloud.discovery.client.simple.instances.incident-service[0].uri",
                    () -> "http://localhost:" + silentServer.getLocalPort());
        }

        @AfterAll
        static void closeServer() throws IOException {
            silentServer.close();
        }

        @Autowired
        private ApplicationContext context;

        @Autowired
        private NearbyIncidentLookup lookup;

        @Test
        void clientExistsAndNeverRetries() {
            FeignClientFactory factory = context.getBean(FeignClientFactory.class);

            assertThat(context.getBean(IncidentClient.class)).isNotNull();
            assertThat(factory.getInstance("incident-service", Retryer.class)).isSameAs(Retryer.NEVER_RETRY);
        }

        @Test
        void silentIncidentServiceCostsOneTimeoutAndThenNothing() {
            Instant start = Instant.now();
            assertThat(lookup.countOpenIncidentsNear(51.7592, 19.4559)).isEmpty();
            Duration first = Duration.between(start, Instant.now());

            start = Instant.now();
            assertThat(lookup.countOpenIncidentsNear(51.7592, 19.4559)).isEmpty();
            Duration second = Duration.between(start, Instant.now());

            // One read timeout of 400 ms and no second attempt (the client's default would wait
            // 60 s); then the pause after a failure. The upper bounds leave room for a slow runner.
            assertThat(first).isBetween(Duration.ofMillis(350), Duration.ofSeconds(10));
            assertThat(second).isLessThan(first);
        }
    }

    @Nested
    @SpringBootTest(properties = {
            "logging.config=classpath:logback-test.xml",
            "app.decision.traffic.incident-lookup.enabled=false",
    })
    @ActiveProfiles("test")
    class Disabled {

        @Autowired
        private ApplicationContext context;

        @Autowired
        private NearbyIncidentLookup lookup;

        @Test
        void noClientIsCreatedAndTheLookupAnswersUnknown() {
            assertThat(context.getBeanNamesForType(IncidentClient.class)).isEmpty();
            assertThat(lookup.countOpenIncidentsNear(51.7592, 19.4559)).isEmpty();
        }
    }
}
