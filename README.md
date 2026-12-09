## Prerequisites
- Java 21
- Docker and Docker compose installed

## General configuration steps
```bash
docker compose down
docker compose up -d --build
```

Only the entry points are published on the host: the frontend (http://localhost:3000), the API gateway
(http://localhost:9191) and Grafana (http://localhost:3001). Databases, Kafka, Eureka, the config-server,
Prometheus, Loki and the services stay inside the docker network. For local debugging, publish them with:

```bash
docker compose -f docker-compose.yml -f docker-compose.debug-ports.yml up -d
```

---

### How to prepare ConfigServer for the first time
In order to access the ConfigServer config registry, ONLY ONCE you need to do this:
1. `ssh-keygen -t ed25519 -C "email"`, where `email` is your github email
2. Visit https://github.com/settings/keys
3. Create new authentication key
4. Copy key from location where you saved generated public key (default `~/.ssh/*.pub`)
5. ssh -T git@github.com

---
## How to access documentation

Documentation from all services are aggregated at the Gateway service. So there is two ways:
1. Open base url of the gateway service and append `/swagger-ui.html`
2. Open `/<service-name>/swagger-ui.html` through the gateway (the services are not published on the host)

Enjoy your Swagger endpoint documentation!

---


# 📊 Observability (Prometheus + Grafana)

This project includes a full **observability stack** based on:

- Prometheus (metrics collection)
- Grafana (visualization)
- Spring Boot Actuator + Micrometer (metrics exposure)

---

## 📍 Access points

| Service        | URL                                       |
|---------------|-------------------------------------------|
| Grafana       | http://localhost:3001                     |
| Prometheus    | http://localhost:9090 (with `docker-compose.debug-ports.yml`) |
| Gateway metrics | http://localhost:9191/actuator/prometheus |

The backend services expose their metrics on the management port `8081`, reachable only inside the docker network.

---

## 🔐 Grafana login

```text
login: admin
password: admin
```

---

## Add Prometheus as Data Source

1. **Go to Grafana**
2. **Navigate to:** `Settings` → `Data Sources` → `Add data source`
3. **Choose:** `Prometheus`
4. **Set URL:** `http://prometheus:9090`
5. **Action:** Click `Save & Test`

---

## 📈 Available Metrics

### 🔑 Auth Service Metrics
| Metric | Description |
| :--- | :--- |
| `auth_login_success_total` | Successful logins |
| `auth_login_failure_total` | Failed logins (tagged by reason) |
| `auth_login_duration_seconds` | Login latency (histogram) |
| `auth_users_count` | Total users |

### 🌐 Gateway Metrics
| Metric | Description |
| :--- | :--- |
| `gateway_requests_duration` | Request duration |
| `gateway_errors_total` | Gateway errors |

### ⚠️ Error Metrics
| Metric | Description |
| :--- | :--- |
| `app_errors_total` | Application errors (tagged by type) |

**Tags:**
* `type=bad_request`
* `type=internal_error`

---

## 🧱 Default Spring Metrics
*Metrics automatically provided by the framework:*

* `http_server_requests_seconds`
* `jvm_memory_used_bytes`
* `system_cpu_usage`
* `hikaricp_connections`

---

## 🔥 Example PromQL Queries

### Error rate
```promql
rate(app_errors_total[1m])
```

### Login failures
```
rate(auth_login_failure_total[1m])
```

### Login success rate
```
rate(auth_login_success_total[1m])
```

### Login latency (P95)
```
histogram_quantile(0.95, rate(auth_login_duration_seconds_bucket[5m]))
```

### HTTP status distribution
```
rate(http_server_requests_seconds_count[1m]) by (status)
```

---

## Logging configuration

Every running service writes logs to the shared volume which then being served by Loki to Grafana. Every log entry should have the `correlationId` that allows to connect log entries from multiple services into one request flow
Here is example log entry:
```json
{
  "message": "Request GET /api/test -> 200",
  "correlationId": "abc-123",
  "service": "api-gateway",
  "level": "INFO"
}
```

Example queries
```
{correlationId="abc-123"} #trace by correlationId
{service-name="api-gateway"} #trace by service logs
```

---

# 🚀 CI/CD (GitHub Actions)

The pipeline lives in `.github/workflows`. We use short-lived feature branches merged into `main` via pull requests.

| Workflow | Trigger | Purpose |
| :--- | :--- | :--- |
| `ci.yml` | PR to `main`, push to `main`, weekly (Mon 05:00 UTC), manual | Build, tests, static analysis with Quality Gate, security checks, container images, system validation |
| `jira-*.yml` | Branch created, PR opened, PR merged | Moves Jira issues: In Progress → Code Review → Done |

```text
Pull request to main               Push to main (merge)
        ↓                                  ↓
Detect changed components          Backend · AI · Frontend (all)
        ↓                          Secret scan · Dockerfile lint · Supply chain
Backend · AI · Frontend            SonarQube Quality Gate
Secret scan · Dockerfile lint              ↓
Supply chain                       Build image → scan image → push (sha-<commit>)
        ↓                                  ↓
SonarQube Quality Gate             Whole-system smoke test
        ↓                                  ↓
CI result                          Observability check
                                           ↓
                                   Load test (JMeter)
                                           ↓
                                   Publish version tags
```

---

## 🔔 Push notifications

Alerts are delivered as Web Push notifications when VAPID keys are configured; without them the rest of the system works and the "Enable alerts" button has no effect.

```bash
cp .env.example .env
npx --yes web-push generate-vapid-keys
```

Put the generated keys into `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY` in `.env` (ignored by git) and restart `notification-service`.

---

## 🧪 Build & Tests

| Component | What runs |
| :--- | :--- |
| Backend (Java) | `./mvnw verify`: build, JUnit tests, JaCoCo coverage |
| AI service (Python) | `ruff check` lint, `pytest` with `pytest-cov` |
| Frontend | ESLint, Vitest, type check and production build |
| Frontend (e2e, Lighthouse) | Playwright end-to-end suite; Lighthouse CI audit with score thresholds |

* A failing test fails the job, and the **CI result** check (required for merging) fails with it.
* On pull requests only the changed components are built; outdated PR runs are cancelled.
* Test reports appear as checks on the PR, backend and AI coverage in the run **Summary** (informational, it never fails the build), and raw reports as `*-test-reports` artifacts (kept for 14 days).

---

## 🔍 Code Quality (SonarQube)

Every PR and push to `main` is analysed by SonarQube Cloud (`sonar-project.properties`) in the `sonarqube-scan` job of `ci.yml`. It runs after the test jobs. Code coverage is not part of the analysis (`sonar.coverage.exclusions=**/*`), so the Quality Gate checks bugs, vulnerabilities, code smells and duplication, not coverage. The scanner waits for the **Quality Gate** result (`sonar.qualitygate.wait`) and fails the job if the gate is not passed:

* on a pull request the **CI result** check fails, so the PR cannot be merged;
* on `main` no image is built or published, because `prepare` depends on `sonarqube-scan`.

---

## 🛡️ Security & Supply Chain

These jobs run on every pull request, every push to `main` and weekly, regardless of which files changed: new CVEs are published every day, so an unchanged dependency can become vulnerable overnight. All of them are part of the required **CI result** check, and images are built only after they pass.

| Job | Tooling | Fails when |
| :--- | :--- | :--- |
| Secret scan | Gitleaks over the **full git history** | A secret is found in any commit (a secret deleted later is still leaked) |
| Dockerfile lint | Hadolint over all 11 Dockerfiles | A warning or error is reported |
| Supply chain | CycloneDX SBOMs → license gate + Grype | A dependency has a denied license, or a vulnerability passes the risk policy below |
| Image scan | Grype on every built image, **before it is pushed** | A vulnerability in the image (OS packages included) passes the risk policy |

### SBOM

One [CycloneDX](https://cyclonedx.org/) SBOM is generated per component from the resolved dependency tree, runtime scope only:

| Component | Generator | File |
| :--- | :--- | :--- |
| Backend (all Maven modules) | `cyclonedx-maven-plugin` (aggregate) | `backend.cdx.json` |
| Frontend | `@cyclonedx/cyclonedx-npm --omit dev` | `frontend.cdx.json` |
| AI service | `cyclonedx-py environment` | `ai-service.cdx.json` |

The SBOMs are both the input for the scans below and a deliverable: they are uploaded with the scan reports as the `supply-chain-reports` artifact (kept for 30 days).

### Risk-based vulnerability gate (EPSS + CISA KEV)

Blocking on CVSS severity alone does not work in practice: a typical Spring Boot service has dozens of "High" CVEs, most of which are never exploited, and teams end up ignoring the gate. `.github/scripts/vuln-gate.py` evaluates every Grype finding against two real-world exploitation signals:

* **[CISA KEV](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)**: the catalog of vulnerabilities known to be exploited in the wild.
* **[EPSS](https://www.first.org/epss/)**: the probability that a CVE will be exploited within the next 30 days.

A finding **blocks** the pipeline when:

* it is listed in CISA KEV, or
* its severity is **High or Critical**, its EPSS score is **≥ 10%**, and a fixed version exists.

Everything else is reported but does not block. The run **Summary** shows blocking findings and the top 10 non-blocking ones ranked by Grype's risk score, with the installed and fixed versions. Blocking findings also appear as error annotations.

A finding that cannot be fixed yet can be accepted in `.grype.yaml` with a `reason`; accepted findings are counted in the summary so they stay visible.

### License compliance

`.github/scripts/license-gate.py` checks every Maven, npm and PyPI package in the SBOMs against `.github/license-policy.json`:

* **Denied**: strong copyleft and non-open-source licenses (GPL, AGPL, SSPL, BUSL, CC-BY-NC, Commons Clause, Hippocratic). A package fails only if **every** license option in its SPDX expression is denied, so `MIT OR GPL-2.0` passes.
* **Allowed**: weak copyleft (LGPL, EPL, MPL) and the GPL Classpath Exception used by the JDK-related libraries.
* **Exceptions**: listed per package with a written reason (currently `react-leaflet`, Hippocratic-2.1).

The summary shows violations, accepted exceptions, packages without license data, and the license distribution.

### Secrets

Gitleaks scans all commits, not only the current files. Findings that were reviewed and are known to be harmless (for example an expired development token) are listed by fingerprint in `.gitleaksignore`; any new finding fails the build. Reports are redacted, so the secret value is never printed in the logs.

### Running the checks locally

```bash
./mvnw -q cyclonedx:makeAggregateBom                              # target/bom.json
docker run --rm -v "$PWD:/repo" anchore/grype:v0.104.0 sbom:/repo/target/bom.json -o json > grype.json
python3 .github/scripts/vuln-gate.py grype.json
python3 .github/scripts/license-gate.py target/bom.json
docker run --rm -v "$PWD:/repo" -w /repo ghcr.io/gitleaks/gitleaks:v8.28.0 git . --redact
ruff check AI
```

---

## 🐳 Container Images

On every push to `main` all 11 images (Spring services, AI service, frontend) are built with Docker Buildx, scanned with Grype and only then pushed to GitHub Container Registry: `ghcr.io/<owner>/<service>`. Images are built only after the tests, the security checks and the SonarQube Quality Gate pass. An image that fails the vulnerability gate is never pushed.

| Tag | When |
| :--- | :--- |
| `sha-<commit>` | Every build (first 12 characters of the commit SHA) |
| `<pom version>-run<run number>` | After the system validation passes |
| `latest` | After the system validation passes |

Version tags are added to the already tested images without rebuilding them.

---

## ✅ System Validation

The whole system is started with `docker compose` from the images built in the same run, then checked by:

| Step | Script | Checks |
| :--- | :--- | :--- |
| Smoke test | `tests/ci/system-smoke.sh` | All services registered in Eureka, gateway health `UP`, gateway rejects requests without a token (401), frontend, AI service and incident-service respond, config-server serves the config repo, internal ports are not published (C3), incident-service accepts only mTLS clients (C5), the gateway rate limits a burst and counts security events (C4) |
| Observability check | `tests/ci/observability-check.sh` | Every service exposes `/actuator/prometheus`, Prometheus scrapes all targets, gateway traffic shows up in `http_server_requests`, logs of every service reach Loki, a request can be traced by `X-Correlation-ID`, security events reach Loki |
| Load test | `tests/ci/load-test.sh` | Runs the JMeter plan from `tests/load_tests` at CI scale against incident-service over mTLS; fails if errors ≥ 1%, p95 ≥ 1000 ms or p99 ≥ 3000 ms |

Checks of internal components run from a throwaway container in the compose network (`tests/ci/lib/in-network.sh`).
Results are shown in the run **Summary** and uploaded as `observability-report` and `load-test-report` artifacts. If anything fails, container logs are uploaded as `system-smoke-logs`.

To run the checks locally against a running system:

```bash
bash tests/ci/system-smoke.sh
bash tests/ci/observability-check.sh   # needs: docker compose up -d prometheus loki alloy
bash tests/ci/load-test.sh
```

---

# 🏭 Industry 4.0 Features

Industry 4.0 elements implemented in the project. Requirement IDs refer to the *Industry 4.0 requirements* document.

| Area | Requirements | Status |
| :--- | :--- | :--- |
| Geolocation | G1–G4 | ✅ Implemented |
| Mobile interface (PWA) | M1–M4 | ⏳ Planned |
| Cybersecurity | C1–C6 | ✅ Implemented |
| Artificial intelligence | A1–A4 | ⏳ Planned |
| Data analysis and IoT | D1–D4 | ⏳ Planned |

## 📍 Geolocation (G1–G4)

Context-aware incident map based on the browser Geolocation API, Leaflet and OpenStreetMap tiles.

- **G1** – after consent, the map shows the user's position and only incidents within a selectable radius (1–10 km).
- **G2** – the incident form fills in the location from GPS; the pin can be corrected on a small map (click or drag).
- **G3** – only the consent decision is stored (`localStorage`, key `city-failure-predictor.geo-consent`, with the consent version and date); the position stays in memory and is sent to the server only as the location of a submitted incident report. Consent can be withdrawn at any time ("Stop using location"), expires after 180 days, is asked again when the consent text changes (`GEO_CONSENT_VERSION`) and is forgotten on logout, so the next user of a shared device is asked again.
- **G4** – without consent, clicking the map selects the area to filter incidents.

Code: `frontend/src/hooks/useGeolocation.ts`, `frontend/src/services/geoConsent.ts`, `frontend/src/utils/geo.ts`, `frontend/src/components/NearbyPanel.tsx`, `frontend/src/components/LocationPicker.tsx`.

> The browser exposes GPS only over HTTPS or `localhost`. For local testing, a location can be simulated in Chrome DevTools → *Sensors*.

## 🔐 Cybersecurity (C3–C5)

- **C3** – roles are enforced on the API gateway (`RouteAuthorizationService`). The services are not published on the host, so the gateway cannot be bypassed; `docker-compose.debug-ports.yml` publishes the internal ports for local debugging only.
- **C4** – the gateway records every rejected request (`AUTHENTICATION_FAILED` 401, `ACCESS_DENIED` 403, `RATE_LIMITED` 429) as a structured log line and in `gateway_security_events_total{type}`; auth-service records `LOGIN_SUCCESS`, `LOGIN_FAILURE` and `ROLE_CHANGED` (failed logins also in `auth_login_failure_total`). In Loki the events carry the `securityEvent` label, e.g. `{securityEvent="ACCESS_DENIED"}`; the *API Gateway* Grafana dashboard shows them. Rate limiting is a per-client-IP token bucket on the gateway (`app.security.rate-limit.*`: burst 60, 20 requests/s), applied before token validation.
- **C5** – traffic from the gateway to the services and between services (Feign) uses mutual TLS. At startup `certs-init` (`security/tls/generate-certs.sh`) creates an internal CA and one certificate per service (CN/SAN = service name); the CA key stays in a volume only that container mounts. With the `mtls` profile (`security/tls/config/`) the services accept only clients with a certificate from that CA, register their https port in Eureka and verify the peer's host name. Health checks and metrics use the separate management port `8081` inside the network. Eureka, the config-server and Kafka still use plaintext inside the docker network.

---

# 🤖 Artificial Intelligence Module

The AI module is implemented as a separate Python-based service located in the dedicated `AI/` directory. Unlike the remaining backend components, which are implemented as Spring Boot microservices, the AI module focuses on machine learning inference and optimization algorithms.

Technologies:

* Python 3.12
* FastAPI
* Apache Kafka
* Pandas
* XGBoost
* Ant Colony Optimization (ACO)

---

## AI Module Architecture

The AI codebase follows a layered architecture:

```text
AI/
├── Domain/
│   ├── Algorithms/
│   ├── Resources/
│   └── Models/
│
├── Execution/
│   ├── Training/
│   └── Inference/
│
├── Orchestration/
│   ├── RequestManager
│   ├── ConfigManager
│   ├── Kafka Consumers
│   ├── Kafka Producers
│   └── Event Mappers
│
└── main.py
```

### Domain Layer

Contains business-oriented AI components:

* machine learning algorithms
* optimization algorithms
* model resources
* configuration files

### Execution Layer

Responsible for model execution:

* model loading
* inference pipelines
* forecasting logic
* route optimization execution

### Orchestration Layer

Responsible for integration with the microservice ecosystem:

* Kafka consumers
* Kafka producers
* request routing
* configuration management
* event mapping

The `RequestManager` acts as the central entry point responsible for dispatching requests to the appropriate AI model.

---

# ⚡ Electricity Consumption Forecasting

The electricity forecasting model predicts future household energy consumption based on historical readings.

The complete prediction flow is fully event-driven:

```text
Data Ingestion Service
        ↓
electricity.readings.raw
        ↓
AI Service
        ↓
predictions.generated
        ↓
Decision Service
        ↓
alerts.created
        ↓
Notification Service
        ↓
Reporting Service
```

The AI Service consumes raw electricity measurements from Kafka, performs inference using an XGBoost model and publishes prediction events back to Kafka.

Generated predictions are automatically evaluated by the Decision Service. High-risk predictions result in alert creation and notification generation.

The Decision Service rates every prediction twice and keeps the higher level:

- **absolute rule** - the same thresholds for every household (`app.decision.thresholds.*`, 1.2 / 1.8 / 2.5 kWh per half hour for the forecast or the upper end of its interval);
- **relative rule** - the forecast against what this household typically uses in that half hour of the day: HIGH from 2 times, CRITICAL from 3 times the typical value (`app.decision.relative.high-ratio`, `critical-ratio`), only when the forecast is at least `floor-kwh` (1.5 kWh) and the typical value has at least `min-samples` (7) readings behind it. Alerts that only this rule raises are limited to one per household and `cooldown` (6 hours, counted between the predicted half hours); the decision is still stored with its level.

Every alert explains itself against the typical value when there is one with at least `min-samples` readings behind it (and it is not next to nothing): an alert of the relative rule ends with "That is 2.5 times the 0.400 kWh this household typically uses in that half hour", an alert of the absolute rule with "That is 80 % above the typical 1.11 kWh for this time of day" - or "33 % below", which tells the reader that this consumption is nothing unusual for that household.

The typical value comes with the prediction (`predictions[].typicalKwh`, `typicalSamples`): the AI Service keeps, per household and half hour of the day (48 slots, UTC), an exponentially weighted mean of the readings (`typical.smoothing` in `AI/Domain/Resources/Configs/electricity/inference_config.json`). It lives in memory, so **after a restart of the AI Service the relative rule is silent for `min-samples` days**, until every slot has been seen often enough again; the cooldown of the Decision Service is in memory too and starts over after its restart.

The floor was set from measured alert volumes (`AI/Evaluation/ELECTRICITY_ALERT_REPORT.md`, 30 households of `datasets/sample/LCL-June2015v2_0.csv`, shipped model): with a floor of 0.5 kWh the relative rule adds one alert per household and day, 23 times the volume of the absolute rule (0.045 per household and day); with 1.5 kWh both rules together stay at 1.5 times that volume. The price is that the relative rule then rarely raises an alert of its own and mostly raises the severity of alerts the absolute rule raises anyway. A floor of 1.0 kWh with a cooldown of 24 hours gives about one alert per household and week at four times the volume; the report has the numbers for choosing.

---

# 🚦 Traffic Forecasting and Anomaly Detection

Traffic follows the same event-driven pattern as electricity:

```text
Data Ingestion Service
        ↓
traffic.readings.raw
        ↓
AI Service
        ↓
traffic.predictions.generated
        ↓
Decision Service
        ↓
alerts.created
        ↓
Notification Service
```

The Data Ingestion Service replays the hourly junction dataset from `datasets/traffic/` (see the README there) through `/data-ingestion/traffic/import/next` or its scheduler (`TRAFFIC_SCHEDULER_ENABLED=true`).

For every reading the AI Service forecasts the next hour for that junction with an XGBoost model and publishes one event. A traffic jam is treated as an anomaly, and the event carries two signals:

| Signal | Meaning |
| :--- | :--- |
| `observation.anomaly` + `anomalyType` | The measured volume is far from the forecast made for that hour: `SURGE` (an unexpected jam) or `DROP` (traffic stopped arriving). |
| `predictions[].congestionExpected` | The forecast for the next hour reaches the congestion threshold of the junction. |

"Far" is decided per junction by an online conformal test (`AI/Domain/Algorithms/traffic_anomaly.py`):

- the score of a reading is `|observed - expected| / max(expected, scale_floor)`, so a junction with 8 vehicles an hour and one with 70 are measured on the same relative scale;
- the score is compared with the last `window` scores of the same junction: `p = (1 + number of scores >= this one) / (n + 1)`. The reading is an anomaly when `p <= alpha` **and** it is at least `min_relative_deviation` of the expected value away;
- the score of a flagged reading is left out of the window, so one jam does not hide the next. After `max_consecutive_excluded` flagged readings in a row, or when the share `max_excluded_share` (default: `alpha`) of the window has been left out, scores are added again: a lasting change of level is absorbed, and the share of ordinary readings with `p <= alpha` stays bounded at about `alpha + max_excluded_share` instead of creeping up;
- a reading in the opposite direction right after an anomaly is the end of that anomaly, not a new one;
- until a junction has `ceil(1/alpha) - 1` scores (`min_calibration`) the old rule is used: at least `z_threshold` forecast standard deviations (one constant stored with the weights) and `min_relative_deviation` away. `observation.detector` says which rule judged the reading (`conformal` or `zscore`), `observation.pValue` is the conformal p-value.

Without real anomalies about `24 * alpha` readings per junction and day get `p <= alpha` (at most about `24 * (alpha + max_excluded_share)` while the full share of scores is being left out); `min_relative_deviation` removes those that are too small to matter. The p-value is exact only if forecast errors are exchangeable, which hourly traffic is not, so the rate is measured rather than assumed.

Once a junction is warm, the published 95 % interval of the forecast is `expected ± q95 * max(expected, scale_floor)`, where `q95` is the conformal 95 % quantile of the calibration scores, instead of the constant standard deviation. The detector state lives in memory: after a restart every junction starts with the old rule again.

The defaults (`alpha` = 0.01, `window` = 720 hours, `scale_floor` = 5 vehicles) were chosen on March-May 2017 and checked on June 2017 by replaying the data set through the real pipeline with injected anomalies: `AI/Evaluation/ANOMALY_REPORT.md` (`python -m AI.Evaluation.traffic_anomaly_evaluation --data-path <traffic.csv>`). In that one test month the conformal detector found injected anomalies about as often as the old rule when everything is pooled (no difference that stands out from the variation between seeds), but not the same ones: it found fewer of the moderate ones (×1.5: 60 % → 38 % of the events, ×0.25: 77 % → 64 %) and more of the large ones (×3: 94 % → 100 %, traffic that stops: 87 % → 96 %), and more on the quiet junction 4 and fewer on the busy junction 1. It raised fewer false alarms (0.20 instead of 0.28 per junction and day) and its 95 % interval covered 97 % of the readings instead of 73 %. With `alpha` = 0.01 about 0.24 readings per junction and day are expected to have `p <= alpha` when nothing is wrong; 0.21 were measured.

Settings live in `AI/Domain/Resources/Configs/traffic/inference_config.json` (`anomaly` section; `"method": "zscore"` switches the conformal test off). `junction_locations` in the same file gives every forecast its `junctionLocation`. The Decision Service turns the signals into `TRAFFIC_ANOMALY_SURGE`, `TRAFFIC_ANOMALY_DROP` and `TRAFFIC_CONGESTION_EXPECTED` alerts; expected congestion is alerted once when it starts.

```json
{
  "predictionBatchId": "…", "source": "ai-service", "junctionId": "3",
  "generatedAt": "2017-03-06T09:00:02Z", "modelType": "xgboost", "modelVersion": "2026-06-14_13-36-24",
  "observation": {
    "timestamp": "2017-03-06T09:00:00Z", "vehicles": 95.0, "expectedVehicles": 27.7,
    "lowerBoundVehicles": 14.1, "upperBoundVehicles": 41.3,
    "anomaly": true, "anomalyType": "SURGE", "anomalyScore": 26.658,
    "pValue": 0.001387, "detector": "conformal"
  },
  "predictions": [{
    "targetTimestamp": "2017-03-06T10:00:00Z", "predictedVehicles": 73.9, "confidence": 0.95,
    "lowerBoundVehicles": 37.7, "upperBoundVehicles": 110.1,
    "congestionThreshold": 30.0, "congestionExpected": true,
    "junctionLocation": {"lat": 51.7694, "lon": 19.4671}
  }]
}
```

When a `TRAFFIC_ANOMALY_SURGE` or `TRAFFIC_ANOMALY_DROP` alert is raised for a junction with a `junctionLocation`, the Decision Service asks the Incident Service for the incidents people reported (`GET /incidents/all`, Feign over mutual TLS like the Reporting Service) and counts the open ones (`OPEN`, `IN_PROGRESS`) within `app.decision.traffic.incident-lookup.radius-km` (1 km, great-circle distance; incident coordinates are `x` = latitude, `y` = longitude). The alert message ends with `N reported incident(s) within 1.0 km.` and one or more make the alert `CRITICAL`. The lookup is an extra and cannot hold an alert up: one attempt with a connect and a read timeout of `timeout-ms` (1500, passed with the call), no retry; on any failure the alert goes out without the sentence and the Incident Service is not asked again for `pause-after-failure` (30 s). An incident whose coordinates cannot be read is logged and not counted. `app.decision.traffic.incident-lookup.enabled=false` switches the lookup off and no client is created.

`anomalyScore` keeps its meaning (signed distance from the forecast in forecast standard deviations). `pValue` is `null` while the old rule is in use, `junctionLocation` is `null` for a junction without coordinates in the config.

`observation` is `null` when there was no forecast for the hour of the reading (the first readings of a junction, or after a gap).

---

# 🚚 Route Optimization (VRP)

The route optimization module solves the Vehicle Routing Problem with Time Windows (VRPTW).

It can be used by the frontend or an operator to calculate the optimal order of visiting incidents or service points.
Unlike electricity and traffic forecasting, it is not based on continuous sensor streams, so it is exposed through a synchronous REST API, reachable through the gateway:

```text
POST /ai/routes/optimize   (gateway)   →   POST /routes/optimize   (AI Service)
```

```json
{
  "depot": {"x": 0, "y": 0},
  "vehicleCapacity": 20,
  "metric": "euclidean",
  "customers": [
    {"id": "inc-1", "x": 2, "y": 1, "demand": 8, "dueTime": 30, "serviceTime": 3},
    {"id": "inc-2", "x": -3, "y": 4, "demand": 9},
    {"id": "inc-3", "x": 5, "y": 5, "demand": 7, "readyTime": 10}
  ]
}
```

The response lists one route per vehicle (`vehicle` 1, 2, ... and `vehicleId` `vehicle-1`, ...) with the arrival and departure time and the priority of every stop, plus `totalDistance`, `totalTravelTime` (driving only, the way back to the depot included, without waiting and service), `objective`, `trafficApplied` and `vehiclesUsed`. Without traffic the travel time equals the distance, so time windows use the unit of the metric: the coordinate unit for `euclidean`, kilometres for `haversine` (`x` = longitude, `y` = latitude). `vehicleCapacity`, `metric`, `seed`, `maxVehicles`, `useTraffic` and the customer fields other than `id`, `x`, `y` are optional. A request that cannot be solved (a demand above the capacity, a time window that a direct trip from the depot misses, more than `max_customers` customers, no plan within `maxVehicles`) is answered with `422` and the reason.

The implementation uses Ant Colony Optimization with 2-opt and Tabu Search to calculate optimized routes and transportation costs.

### Priorities and the objective

A customer may carry `priority` 1..5 (default 1, 5 = most urgent). Every comparison of two plans uses one objective:

```text
objective = Σ distance + priority_weight · Σ (priority − 1) · arrival + vehicle_cost · vehicles sent out
```

* While every priority is 1, the objective is the distance alone and plans are the same as before priorities existed.
* As soon as one stop is urgent, the last two terms count. Every vehicle starts at the same time, so the priority term alone would send out a vehicle per urgent stop; `vehicle_cost` prices that. It is `vehicle_cost_round_trips` times the average depot–stop round trip of the request, so it means the same in kilometres and in any coordinate unit. With the default of 4 a stop of priority 5 gets a vehicle of its own only when that brings it forward by more than two average round trips.
* `maxVehicles` caps the number of routes; when the solver finds no plan within it the answer is `422`.
* `totalDistance` is always the sum of the route distances, whatever the objective.

### Travel times from the traffic forecast

`"useTraffic": true` (only with `"metric": "haversine"`, otherwise `422`) makes edges near congested junctions slower:

```text
travel time = distance · (1 + k · congestion)
congestion  = largest clamp(congestion_ratio − ratio_free, 0, c_max) over the junctions within radius_km of the edge
```

`congestion_ratio` is the forecast of a junction divided by its congestion threshold; junction coordinates come from `junction_locations` in the traffic config. Time windows, arrival times and `totalTravelTime` use the travel time, distances stay distances. The forecasts are read once at the start of a request. Their timestamps come from replayed historical data, so they are not compared with the clock: the latest forecast of each junction is used as it is. `trafficApplied` is true when at least one junction with a forecast lay within `radius_km` of an edge between two points of the request (also when that junction is flowing freely), and false when there was nothing to apply, e.g. before the first forecast. A customer still has to be reachable in time on a direct trip from the depot. Traffic decides which plans keep their time windows and, through the arrival times, how urgent stops are ordered; without time windows and priorities plans are still compared by distance, and when no edge is slowed down the plan is the one without traffic.

### Re-planning

```text
POST /ai/routes/replan   (gateway)   →   POST /routes/replan   (AI Service)
```

```json
{
  "depot": {"x": 0, "y": 0},
  "metric": "euclidean",
  "now": 120.0,
  "vehicleCapacity": 20,
  "useTraffic": false,
  "allowNewVehicles": true,
  "vehicles": [
    {"vehicleId": "crew-1", "position": {"x": 10, "y": 0}, "availableAt": 125.0, "load": 12,
     "remainingStops": [{"id": "inc-2", "x": 20, "y": 0, "demand": 5}]}
  ],
  "newCustomers": [{"id": "inc-9", "x": 15, "y": 0, "demand": 3, "priority": 4}]
}
```

* Stops that were served are not sent. A vehicle goes on from `position` at `availableAt` (not before `now`) with `load` of its capacity already used; a new vehicle leaves the depot at `now`. Every route ends at the depot.
* New customers are inserted one at a time, always the customer and the place that raise the objective least: into the rest of a route or, with `allowNewVehicles`, into a new vehicle (`new-1`, ...). By distance alone a detour of a vehicle on the road never costs more than a trip from the depot, so a new vehicle is used when no vehicle on the road can take the stop, or when an urgent stop is worth the vehicle cost. Then 2-opt and relocation go over the stops that are not served yet; a remaining stop changes its place or its vehicle only when that lowers the objective and stays feasible. Vehicles on the road are not charged the vehicle cost.
* A new customer that fits nowhere is returned in `unassigned` with a `reason`: `no_vehicle` (no vehicle in the request and no new one allowed), `capacity` (no vehicle that was tried has room, a new one included when allowed) or `time_window` (a vehicle has room, but no place meets the time windows).
* A remaining stop that the given order already reaches too late is reported with `"late": true`. It stays where it is, with every stop before it on that route; new stops are planned behind it.
* The response has the shape of `/routes/optimize` plus `unassigned`. Vehicles keep their `vehicleId`; one without stops is returned with an empty `stops` list. `totalDistance` counts what is still to be driven from `position`, the way back to the depot included.
* Re-planning uses no random numbers: the same request gives the same plan. `422`: remaining stops that exceed the capacity of their vehicle, repeated ids, too many stops.

### Settings

Optional sections of `AI/Domain/Resources/Configs/vrp/inference_config.json`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `objective.priority_weight` | 0.5 | distance units that one time unit of waiting at a stop of priority 2 is worth |
| `objective.vehicle_cost_round_trips` | 4.0 | cost of sending out a vehicle, in average depot–stop round trips |
| `traffic.k` | 1.0 | slowdown per unit of congestion |
| `traffic.ratio_free` | 0.5 | congestion ratio up to which traffic flows freely |
| `traffic.c_max` | 1.5 | cap of the congestion of a junction |
| `traffic.radius_km` | 0.5 | how near a junction has to be to an edge to slow it down |
| `local_search.neighbours` | 10 | nearest neighbours a move is tried with when priorities or traffic are on |

Example use cases:

* emergency response planning
* utility maintenance routing
* logistics optimization
* city service vehicle scheduling

---

## Live Forecast Quality

The AI Service scores its own forecasts while it runs (`AI/Orchestration/forecast_monitor.py`, one monitor per stream). The yardstick is the naive forecast "next value = last value": a model that does not beat it adds nothing.

A reading is scored only when it is a true pair: the model forecast made for exactly its timestamp exists **and** the previous real reading of the same household / junction is exactly one step older. Readings after a gap, after an interpolated step or delivered twice are not scored. Each household / junction keeps its last `window` pairs and gets `ratio = sum of model errors / sum of naive errors`; the value of the stream is the **median** of those ratios, so large consumers do not decide it. Below 1 the model beats the naive forecast. A household / junction that has not reported for two windows is forgotten, so the median is that of the ones that still report. Everything is kept in memory and starts over after a restart.

`GET /metrics` of the AI Service (Prometheus job `ai-service`, Grafana dashboard *AI Forecast Quality*) serves, per `stream` (`electricity`, `traffic`):

| Metric | Meaning |
| --- | --- |
| `ai_forecast_error_ratio` | median ratio of the households / junctions; `NaN` until one of them has `min_pairs` pairs |
| `ai_forecast_model_mae`, `ai_forecast_naive_mae` | mean absolute error of both forecasts over all pairs in the windows (pooled, for reference) |
| `ai_forecast_entities_scored` | households / junctions that have a ratio |
| `ai_forecast_pairs_total` | readings scored since the start |
| `ai_forecast_fallback_recommended` | 1 while the ratio says the naive forecast would be the better one to publish |
| `ai_forecast_fallback_active` | 1 while the naive forecast is published |

Settings live in the `monitoring` section of `AI/Domain/Resources/Configs/<electricity|traffic>/inference_config.json`:

| Setting | Electricity | Traffic | Meaning |
| --- | --- | --- | --- |
| `window` | 48 | 24 | pairs kept per household / junction (one day) |
| `min_pairs` | 24 | 12 | pairs a household / junction needs before it has a ratio |
| `min_entities` | 10 | 2 | households / junctions with a full window that are needed before anything is recommended |
| `margin` | 0.10 | 0.10 | the fallback is recommended above `1 + margin` and the model again below `1 - margin`; in between nothing changes |
| `hold_windows` | 7 | 7 | how long the ratio has to stay beyond the bound before the recommendation changes, in windows of the stream (a week) |
| `fallback_enabled` | false | false | whether a recommendation changes what is published |

The margin alone is not enough: the ratio of a one-day window swings with the week. Replaying January-June 2017 of the traffic data set, the recommendation changed 44 times in 181 days without the hold and not once with it (also with a hold of one window). With the hold two changes are never closer than a week of readings; it is counted in steps of the stream, not on the clock, so a replay that runs faster than real time does not shorten it. While fewer than `min_entities` households / junctions with a full window are reporting, the recommendation keeps the value it has.

### Automatic fallback (built, switched off)

With `"fallback_enabled": true` a recommendation changes what is published: while the fallback is recommended the forecast is the naive one - the predicted value is the last real reading, `modelType` is `persistence-fallback` and `modelVersion` is `naive`. The model keeps being scored in the background, and it is published again once the ratio has stayed below `1 - margin` for the hold. To turn it on, set the flag in the `monitoring` section of the stream's `inference_config.json` and rebuild / restart the AI Service; each stream has its own flag and its own state.

The naive forecast always carries a 95 % interval, because the chart, the Decision Service and the traffic anomaly test read it:

- **electricity** - the reading plus / minus the 95 % quantile of the household's own last 48 naive errors, not below 0. While the household has fewer than 19 pairs it is the wider of its largest error so far and the model's interval. A household with neither keeps the model's forecast: a naive forecast is never published without an interval.
- **traffic** - the anomaly test is calibrated per forecaster. Scores of the naive forecast never enter the model's calibration window and the other way round; a forecaster that takes over goes on with the scores from the last time it was published. The first time it has none, so its readings are judged by the cold-start rule (`z_threshold`, with the model's standard deviation) until it has `min_calibration` scores of its own, then by the conformal test again. A reading is always compared with the forecast that was published for it.

**What enabling it means with the weights that are shipped now.** The numbers below were measured once, in December 2026, by replaying real data through the pipeline with a producer that only records; the replay scripts are not part of the repository.

- *Electricity* (30 households of `datasets/sample/LCL-June2015v2_0.csv`, 3 000 readings each): the model loses to the naive forecast for 27 of the 30 households (MAE 0.201 against 0.107 kWh, median ratio 1.7), so about eight days after ten households have started to report **the published forecast becomes the naive one and stays that way**. Its interval is honest and therefore wide: it covers 95.9 % of the readings and is 0.79 kWh wide on average, where the model's covers 51 % and is 0.27 kWh wide. The Decision Service raises an alert when the upper end of the interval reaches 1.8 kWh, so on the same readings the forecasts at alert level go from 105 to 6 999 (0.06 to 4.1 per household and day). **Do not enable the electricity fallback before that rule is revisited.**
- *Traffic* (January-June 2017): pooled over all readings the model is a little worse than the naive forecast (MAE 4.07 against 3.74 vehicles), but only because of the busiest junction (ratio 1.41); on the other three it is better (0.81-0.95), the median is 0.90 and the fallback is never recommended. If it were active, the anomaly test would still work, but less well, because a forecast that repeats the last reading is surprised only by the first hour of a jam and reports the end of a jam that lasted as a `DROP`: with injected anomalies (June 2017, 20 seeds, the protocol of `AI/Evaluation/ANOMALY_REPORT.md`) it finds 41 % of the events instead of 53 %, with 0.25 instead of 0.20 false alarms per junction and day, and its interval covers 96 % of the readings. Switching on 1 June, with the cold-start rule for the first 99 hours, gives the same picture (42 %, 0.23, 97 %).

---

## AI Service Health Check

```http
GET /ai-service/health
```

Example response:

```json
{
  "status": "UP",
  "service": "ai-service",
  "models": [
    "electricity",
    "traffic",
    "vrp"
  ]
}
```

---

## Kafka Topics Used By AI

### Electricity Pipeline

```text
electricity.readings.raw
predictions.generated
```

### Traffic Pipeline

```text
traffic.readings.raw
traffic.predictions.generated
```

### Shared Topics

```text
alerts.created
incidents.created
incidents.updated
```

The AI module integrates with the rest of the platform through Apache Kafka and supports an event-driven architecture for predictive analytics and alert generation.
