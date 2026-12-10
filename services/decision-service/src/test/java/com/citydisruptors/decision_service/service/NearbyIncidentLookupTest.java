package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.client.IncidentClient;
import com.citydisruptors.decision_service.client.dto.ReportedIncident;
import com.citydisruptors.decision_service.client.dto.ReportedIncident.Coordinates;
import feign.RetryableException;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;

import java.time.Duration;
import java.util.Arrays;
import java.util.List;
import java.util.OptionalInt;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class NearbyIncidentLookupTest {

    // junction 1 of the traffic config
    private static final double LAT = 51.7592;
    private static final double LON = 19.4559;

    private final IncidentClient client = mock(IncidentClient.class);
    private final SimpleMeterRegistry registry = new SimpleMeterRegistry();

    @Test
    void countsOpenIncidentsWithinTheRadius() {
        when(client.getIncidents(any())).thenReturn(List.of(
                incident("OPEN", "51.7589", "19.4560"),          // 35 m away
                incident("IN_PROGRESS", "51.7650", "19.4559"),   // 650 m north
                incident("RESOLVED", "51.7592", "19.4559"),      // on the spot, but closed
                incident("OPEN", "51.7700", "19.4400"),          // 1.6 km away
                incident("OPEN", "19.4559", "51.7592")           // latitude and longitude swapped
        ));

        assertThat(lookup(Duration.ofSeconds(30)).countOpenIncidentsNear(LAT, LON)).hasValue(2);
    }

    @Test
    void incidentWithUnreadableCoordinatesIsSkippedAndTheOthersAreCounted() {
        when(client.getIncidents(any())).thenReturn(Arrays.asList(
                incident("OPEN", "51.7589", "19.4560"),
                incident("OPEN", "north", "19.4560"),
                incident("OPEN", null, "19.4560"),
                incident("OPEN", "951.7589", "19.4560"),
                incident("OPEN", "NaN", "19.4560"),
                new ReportedIncident(UUID.randomUUID(), null, "OPEN"),
                new ReportedIncident(UUID.randomUUID(), new Coordinates("EPSG:4326", "51.7589", "19.4560"), null),
                null
        ));

        assertThat(lookup(Duration.ofSeconds(30)).countOpenIncidentsNear(LAT, LON)).hasValue(1);
    }

    @Test
    void noIncidentsAtAllIsZeroAndNotUnknown() {
        when(client.getIncidents(any())).thenReturn(List.of());
        assertThat(lookup(Duration.ofSeconds(30)).countOpenIncidentsNear(LAT, LON)).hasValue(0);

        when(client.getIncidents(any())).thenReturn(null);
        assertThat(lookup(Duration.ofSeconds(30)).countOpenIncidentsNear(LAT, LON)).hasValue(0);
    }

    @Test
    void failedCallIsUnknownAndTheServiceIsLeftAloneForAWhile() {
        when(client.getIncidents(any())).thenThrow(mock(RetryableException.class));
        NearbyIncidentLookup lookup = lookup(Duration.ofSeconds(30));

        assertThat(lookup.countOpenIncidentsNear(LAT, LON)).isEqualTo(OptionalInt.empty());
        assertThat(lookup.countOpenIncidentsNear(LAT, LON)).isEqualTo(OptionalInt.empty());

        verify(client, times(1)).getIncidents(any());
        assertThat(registry.counter("decision.traffic.incident.lookup.failed").count()).isEqualTo(1.0);
    }

    @Test
    void lookupIsTriedAgainOnceThePauseIsOver() {
        when(client.getIncidents(any()))
                .thenThrow(new IllegalStateException("no instance of incident-service"))
                .thenReturn(List.of(incident("OPEN", "51.7589", "19.4560")));
        NearbyIncidentLookup lookup = lookup(Duration.ZERO);

        assertThat(lookup.countOpenIncidentsNear(LAT, LON)).isEmpty();
        assertThat(lookup.countOpenIncidentsNear(LAT, LON)).hasValue(1);
    }

    @Test
    void withoutAClientTheLookupIsOff() {
        NearbyIncidentLookup off = new NearbyIncidentLookup(provider(null), 1.0, 1500, Duration.ofSeconds(30), registry);

        assertThat(off.countOpenIncidentsNear(LAT, LON)).isEmpty();
    }

    @Test
    void distanceIsTheGreatCircleDistance() {
        // one degree of latitude is about 111.2 km; junction 1 to junction 4 of the traffic config is about 3.05 km
        assertThat(NearbyIncidentLookup.distanceKm(51.0, 19.0, 52.0, 19.0)).isCloseTo(111.2, within(0.1));
        assertThat(NearbyIncidentLookup.distanceKm(LAT, LON, 51.7607, 19.5002)).isCloseTo(3.05, within(0.02));
        assertThat(NearbyIncidentLookup.distanceKm(LAT, LON, LAT, LON)).isZero();
    }

    private NearbyIncidentLookup lookup(Duration pauseAfterFailure) {
        return new NearbyIncidentLookup(provider(client), 1.0, 1500, pauseAfterFailure, registry);
    }

    @SuppressWarnings("unchecked")
    private static ObjectProvider<IncidentClient> provider(IncidentClient client) {
        ObjectProvider<IncidentClient> provider = mock(ObjectProvider.class);
        when(provider.getIfAvailable()).thenReturn(client);
        return provider;
    }

    private static ReportedIncident incident(String status, String x, String y) {
        return new ReportedIncident(UUID.randomUUID(), new Coordinates("EPSG:4326", x, y), status);
    }
}
