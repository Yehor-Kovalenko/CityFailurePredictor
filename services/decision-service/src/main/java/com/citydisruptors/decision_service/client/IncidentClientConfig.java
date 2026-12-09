package com.citydisruptors.decision_service.client;

import feign.Retryer;
import org.springframework.context.annotation.Bean;

/**
 * Settings of the incident client only (not a @Configuration, so it is not applied
 * to other Feign clients). The lookup is an extra on top of an alert and is never
 * tried twice.
 */
public class IncidentClientConfig {

    @Bean
    public Retryer incidentRetryer() {
        return Retryer.NEVER_RETRY;
    }
}
