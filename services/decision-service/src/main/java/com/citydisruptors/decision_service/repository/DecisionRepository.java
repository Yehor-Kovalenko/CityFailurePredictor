package com.citydisruptors.decision_service.repository;

import com.citydisruptors.decision_service.entity.Decision;
import com.citydisruptors.decision_service.entity.RiskLevel;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

public interface DecisionRepository extends JpaRepository<Decision, UUID> {

    Optional<Decision> findByPredictionId(String predictionId);

    List<Decision> findByRiskLevel(RiskLevel riskLevel);

    List<Decision> findByCreatedAtBetween(Instant from, Instant to);

    String LIKE_ESCAPE = "!";

    /** At most one page of a household's decisions, latest target timestamp first. */
    List<Decision> findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(String householdId, Pageable pageable);

    /** At most one page of distinct household ids matching a LIKE pattern escaped with {@link #LIKE_ESCAPE}. */
    @Query("select distinct d.householdId from Decision d"
            + " where lower(d.householdId) like lower(:pattern) escape '" + LIKE_ESCAPE + "'"
            + " order by d.householdId")
    List<String> findHouseholdIds(@Param("pattern") String pattern, Pageable pageable);
}
