package com.citydisruptors.decision_service.client.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;

import java.util.UUID;

/** What the decision service reads of an incident. In coordinates x is the latitude and y the longitude. */
@JsonIgnoreProperties(ignoreUnknown = true)
public record ReportedIncident(
        UUID id,
        Coordinates coordinates,
        String status
) {

    @JsonIgnoreProperties(ignoreUnknown = true)
    public record Coordinates(
            String crs,
            String x,
            String y
    ) {
    }
}
