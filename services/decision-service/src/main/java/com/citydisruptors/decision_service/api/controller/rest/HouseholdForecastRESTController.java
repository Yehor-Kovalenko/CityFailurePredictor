package com.citydisruptors.decision_service.api.controller.rest;

import com.citydisruptors.decision_service.api.dto.HouseholdForecastPoint;
import com.citydisruptors.decision_service.service.HouseholdForecastService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigInteger;
import java.util.List;

@RestController
@RequestMapping("/decision/households")
public class HouseholdForecastRESTController {

    private static final BigInteger MAX_LIMIT = BigInteger.valueOf(HouseholdForecastService.MAX_LIMIT);

    private final HouseholdForecastService forecastService;

    public HouseholdForecastRESTController(HouseholdForecastService forecastService) {
        this.forecastService = forecastService;
    }

    // The gateway lets ROLE_USER read only paths below "/decision/households/",
    // so the list is also served with the trailing slash.
    @GetMapping({"", "/"})
    public List<String> getHouseholds(@RequestParam(name = "q", required = false) String query) {
        return forecastService.findHouseholdIds(query);
    }

    @GetMapping("/{householdId}/forecast")
    public List<HouseholdForecastPoint> getForecast(
            @PathVariable String householdId,
            @RequestParam(name = "limit", required = false) String limit
    ) {
        return forecastService.latestForecast(householdId, parseLimit(limit))
                .stream()
                .map(HouseholdForecastPoint::from)
                .toList();
    }

    // Read as text so that a value beyond the int range is clamped like any other
    // out-of-range value instead of failing the type conversion.
    private static int parseLimit(String raw) {
        if (raw == null || raw.isBlank()) {
            return HouseholdForecastService.DEFAULT_LIMIT;
        }
        try {
            return new BigInteger(raw.trim()).max(BigInteger.ZERO).min(MAX_LIMIT).intValue();
        } catch (NumberFormatException ex) {
            throw new IllegalArgumentException("limit must be a whole number");
        }
    }
}
