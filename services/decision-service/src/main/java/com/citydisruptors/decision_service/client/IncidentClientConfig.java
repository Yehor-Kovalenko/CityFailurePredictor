package com.citydisruptors.decision_service.client;

import feign.Request;
import feign.Retryer;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;

import java.util.concurrent.TimeUnit;

/**
 * Settings of the incident client only (not a @Configuration, so it is not applied
 * to other Feign clients). The lookup is an extra on top of an alert: it gets a
 * short time to answer and is never tried twice.
 */
public class IncidentClientConfig {

    @Bean
    public Request.Options incidentRequestOptions(
            @Value("${app.decision.traffic.incident-lookup.timeout-ms:1500}") long timeoutMs
    ) {
        return new Request.Options(timeoutMs, TimeUnit.MILLISECONDS, timeoutMs, TimeUnit.MILLISECONDS, true);
    }

    @Bean
    public Retryer incidentRetryer() {
        return Retryer.NEVER_RETRY;
    }
}
