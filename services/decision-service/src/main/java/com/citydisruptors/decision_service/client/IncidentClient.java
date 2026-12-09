package com.citydisruptors.decision_service.client;

import com.citydisruptors.decision_service.client.dto.ReportedIncident;
import feign.Request;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;

import java.util.List;

@FeignClient(name = "incident-service", configuration = IncidentClientConfig.class)
public interface IncidentClient {

    /**
     * Every incident: the incident service has no query by place and ignores the status filter.
     * The timeouts travel with the call, so no client property can stretch them.
     */
    @GetMapping("/incidents/all")
    List<ReportedIncident> getIncidents(Request.Options timeouts);
}
