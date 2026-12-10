package com.citydisruptors.api_gateway.security;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpMethod;

import static org.assertj.core.api.Assertions.assertThat;

class RouteAuthorizationServiceTest {

    private final RouteAuthorizationService service = new RouteAuthorizationService();

    @Test
    void userCanPlanRoutes() {
        assertThat(service.hasAccess("/ai/routes/optimize", HttpMethod.POST, "ROLE_USER")).isTrue();
    }

    @Test
    void userCannotReachOtherAiEndpoints() {
        assertThat(service.hasAccess("/ai/routes/optimize", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/ai/health", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/ai/routes/optimize/extra", HttpMethod.POST, "ROLE_USER")).isFalse();
    }

    @Test
    void userCanReplanRoutes() {
        assertThat(service.hasAccess("/ai/routes/replan", HttpMethod.POST, "ROLE_USER")).isTrue();
        assertThat(service.hasAccess("/ai/routes/replan", HttpMethod.GET, "ROLE_USER")).isFalse();
    }

    @Test
    void userCanOnlyReadHouseholdForecasts() {
        assertThat(service.hasAccess("/decision/households/MAC000002/forecast", HttpMethod.GET, "ROLE_USER")).isTrue();
        assertThat(service.hasAccess("/decision/households", HttpMethod.GET, "ROLE_USER")).isTrue();
        assertThat(service.hasAccess("/decision/households/", HttpMethod.GET, "ROLE_USER")).isTrue();
        assertThat(service.hasAccess("/decision/householdsX", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/households/MAC000002/forecast", HttpMethod.POST, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/decisions", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/test-prediction", HttpMethod.POST, "ROLE_USER")).isFalse();
    }

    @Test
    void userCannotLeaveAnAllowedPrefixWithDotSegments() {
        assertThat(service.hasAccess("/decision/households/../decisions", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/households/%2e%2e/decisions", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/households/%2E%2E/decisions", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/incidents//../decision/decisions", HttpMethod.GET, "ROLE_USER")).isFalse();
        assertThat(service.hasAccess("/decision/households/MAC000002/forecast", HttpMethod.GET, "ROLE_USER")).isTrue();
    }

    @Test
    void adminCanReachAiService() {
        assertThat(service.hasAccess("/ai/health", HttpMethod.GET, "ROLE_ADMIN")).isTrue();
    }

    @Test
    void aiRoutesAreNotPublic() {
        assertThat(service.isPublicPath("/ai/routes/optimize")).isFalse();
        assertThat(service.hasAccess("/ai/routes/optimize", HttpMethod.POST, null)).isFalse();
    }
}
