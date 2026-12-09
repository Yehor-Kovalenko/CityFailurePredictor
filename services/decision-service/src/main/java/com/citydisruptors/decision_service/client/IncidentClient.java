package com.citydisruptors.decision_service.client;

import com.citydisruptors.decision_service.client.dto.ReportedIncident;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;

import java.util.List;

@FeignClient(name = "incident-service", configuration = IncidentClientConfig.class)
public interface IncidentClient {

    /** Every incident: the incident service has no query by place and ignores the status filter. */
    @GetMapping("/incidents/all")
    List<ReportedIncident> getIncidents();
}
