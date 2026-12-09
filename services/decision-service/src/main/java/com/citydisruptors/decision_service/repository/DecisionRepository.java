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

    /** At most one page of a household's decisions, latest target timestamp first. */
    List<Decision> findByHouseholdIdOrderByTargetTimestampDescCreatedAtDesc(String householdId, Pageable pageable);

    /** At most one page of distinct household ids matching a LIKE pattern in which "!" is the escape character. */
    @Query("select distinct d.householdId from Decision d"
            + " where lower(d.householdId) like lower(:pattern) escape '!'"
            + " order by d.householdId")
    List<String> findHouseholdIdsLike(@Param("pattern") String pattern, Pageable pageable);

    /** At most one page of distinct, sorted household ids that start with {@code prefix}, ignoring case. */
    default List<String> findHouseholdIdsByPrefix(String prefix, Pageable pageable) {
        String escaped = prefix
                .replace("!", "!!")
                .replace("%", "!%")
                .replace("_", "!_");
        return findHouseholdIdsLike(escaped + "%", pageable);
    }
}
