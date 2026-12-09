package com.citydisruptors.decision_service.service;

import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.repository.DecisionRepository;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Read side of the stored decisions for the consumption forecast view.
 * Every query is limited and ordered by the database.
 */
@Service
public class HouseholdForecastService {

    public static final int DEFAULT_LIMIT = 96;
    public static final int MAX_LIMIT = 500;
    static final int MAX_HOUSEHOLDS = 200;

    private final DecisionRepository repository;

    public HouseholdForecastService(DecisionRepository repository) {
        this.repository = repository;
    }

    /** Sorted household ids starting with {@code query} (case-insensitive), at most {@link #MAX_HOUSEHOLDS}. */
    @Transactional(readOnly = true)
    public List<String> findHouseholdIds(String query) {
        String prefix = query == null ? "" : query.trim();
        return repository.findHouseholdIds(escapeLike(prefix) + "%", PageRequest.of(0, MAX_HOUSEHOLDS));
    }

    /**
     * The decisions with the latest target timestamps of a household, oldest first.
     * A replayed reading produces a second decision for the same target timestamp;
     * only the most recently created one is returned, so the result can be shorter
     * than {@code limit}.
     */
    @Transactional(readOnly = true)
    public List<Decision> latestForecast(String householdId, int limit) {
        int pageSize = Math.clamp(limit, 1, MAX_LIMIT);
        List<Decision> newestFirst = repository.findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(
                householdId,
                PageRequest.of(0, pageSize)
        );

        Set<Instant> seenTargets = new HashSet<>();
        List<Decision> forecast = new ArrayList<>(newestFirst.size());
        for (Decision decision : newestFirst) {
            if (seenTargets.add(decision.getTargetTimestamp())) {
                forecast.add(decision);
            }
        }
        return forecast.reversed();
    }

    private static String escapeLike(String value) {
        String escape = DecisionRepository.LIKE_ESCAPE;
        return value
                .replace(escape, escape + escape)
                .replace("%", escape + "%")
                .replace("_", escape + "_");
    }
}
