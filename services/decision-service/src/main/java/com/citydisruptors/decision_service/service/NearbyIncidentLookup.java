package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.client.IncidentClient;
import com.citydisruptors.decision_service.client.dto.ReportedIncident;
import feign.Request;
import io.micrometer.core.instrument.MeterRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.OptionalInt;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/**
 * Counts the incidents people reported near a place. It is an extra on top of an
 * alert and must never hold it up: any failure is logged and answered with
 * "unknown", and after a failure the incident service is left alone for a while
 * so that a series of alerts does not wait for the timeout again and again.
 */
@Component
public class NearbyIncidentLookup {

    private static final Logger log = LoggerFactory.getLogger(NearbyIncidentLookup.class);

    private static final double EARTH_RADIUS_KM = 6371.0088;
    private static final Set<String> OPEN_STATUSES = Set.of("OPEN", "IN_PROGRESS");

    private final IncidentClient client;
    private final double radiusKm;
    private final Request.Options timeouts;
    private final Duration pauseAfterFailure;
    private final MeterRegistry registry;

    private volatile Instant pausedUntil = Instant.MIN;

    public NearbyIncidentLookup(
            ObjectProvider<IncidentClient> client,
            @Value("${app.decision.traffic.incident-lookup.radius-km:1.0}") double radiusKm,
            @Value("${app.decision.traffic.incident-lookup.timeout-ms:1500}") long timeoutMs,
            @Value("${app.decision.traffic.incident-lookup.pause-after-failure:PT30S}") Duration pauseAfterFailure,
            MeterRegistry registry
    ) {
        // Absent when app.decision.traffic.incident-lookup.enabled is false.
        this.client = client.getIfAvailable();
        this.radiusKm = radiusKm;
        // the same limit for connecting and for reading the answer
        this.timeouts = new Request.Options(timeoutMs, TimeUnit.MILLISECONDS, timeoutMs, TimeUnit.MILLISECONDS, true);
        this.pauseAfterFailure = pauseAfterFailure;
        this.registry = registry;
    }

    public double radiusKm() {
        return radiusKm;
    }

    /** Open incidents within the radius; empty when the lookup is off, paused or failed. */
    public OptionalInt countOpenIncidentsNear(double latitude, double longitude) {
        if (client == null || Instant.now().isBefore(pausedUntil)) {
            return OptionalInt.empty();
        }

        try {
            List<ReportedIncident> incidents = client.getIncidents(timeouts);

            long nearby = incidents == null ? 0 : incidents.stream()
                    .filter(NearbyIncidentLookup::isOpen)
                    .filter(incident -> isWithinRadius(incident, latitude, longitude))
                    .count();

            return OptionalInt.of((int) nearby);
        } catch (RuntimeException ex) {
            pausedUntil = Instant.now().plus(pauseAfterFailure);
            registry.counter("decision.traffic.incident.lookup.failed").increment();
            log.warn("Incident lookup failed, the alert goes out without it; next try after {}: {}",
                    pauseAfterFailure, ex.toString());

            return OptionalInt.empty();
        }
    }

    private static boolean isOpen(ReportedIncident incident) {
        // Set.of(..).contains(null) throws
        return incident != null && incident.status() != null && OPEN_STATUSES.contains(incident.status());
    }

    private boolean isWithinRadius(ReportedIncident incident, double latitude, double longitude) {
        ReportedIncident.Coordinates coordinates = incident.coordinates();

        try {
            if (coordinates == null || coordinates.x() == null || coordinates.y() == null) {
                throw new NumberFormatException("missing");
            }

            double incidentLatitude = Double.parseDouble(coordinates.x().trim());
            double incidentLongitude = Double.parseDouble(coordinates.y().trim());

            if (!(Math.abs(incidentLatitude) <= 90 && Math.abs(incidentLongitude) <= 180)) {
                throw new NumberFormatException("outside the range of latitude and longitude");
            }

            return distanceKm(latitude, longitude, incidentLatitude, incidentLongitude) <= radiusKm;
        } catch (NumberFormatException ex) {
            log.warn("Incident {} is not counted, its coordinates cannot be read: {}", incident.id(), ex.getMessage());

            return false;
        }
    }

    /** Great-circle (haversine) distance in kilometres. */
    static double distanceKm(double latitude1, double longitude1, double latitude2, double longitude2) {
        double latitudeDelta = Math.toRadians(latitude2 - latitude1);
        double longitudeDelta = Math.toRadians(longitude2 - longitude1);

        double a = Math.pow(Math.sin(latitudeDelta / 2), 2)
                + Math.cos(Math.toRadians(latitude1)) * Math.cos(Math.toRadians(latitude2))
                * Math.pow(Math.sin(longitudeDelta / 2), 2);

        return 2 * EARTH_RADIUS_KM * Math.asin(Math.sqrt(a));
    }
}
