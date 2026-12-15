# AI work on branch `ai` – what was done and what is open

State of 10 December 2026. Everything described here is on the local branch `ai` (35 commits ahead of `main`,
108 files, about 16,700 added lines, of which about 7,500 are tests and 4,600 are offline analysis code).
Nothing is pushed and no model weights were replaced.

## 1. How the work was organised

| Branch | Content | Commits |
| :--- | :--- | ---: |
| `ai` | integration branch; shared foundation, the fixes after review and this summary | 7 |
| `ai-routes-traffic` | traffic-aware travel times, priorities, re-planning | 6 |
| `ai-anomalies` | conformal traffic detector, evaluation, relative thresholds, incident link | 5 |
| `ai-living-system` | forecast chart, live quality metrics, fallback, alert explanation | 9 |
| `ai-forecast-experiments` | comparison of forecasting models | 8 |

All four stream branches are merged into `ai`.

Process: a design note for all streams was reviewed by an independent, read-only reviewer **before** any code
was written. It was rejected with five blocking findings (the fallback would have switched on immediately and
silently stopped traffic anomaly detection; three streams would have edited the same files; the incident
lookup assumed an API that does not exist; the re-planning contract was undefined; priorities would have
broken the solver's move evaluation). The design was changed and a small shared foundation was put on `ai`
first, so that every file had one owning stream. Each stream then ran its own review; the route solver and the
integration of all streams were reviewed once more at the end. That last review found one blocking defect,
which is fixed (section 5).

## 2. What was built

### Routes (`AI/Domain/Algorithms/VRPTW.py`, `AI/Orchestration/routes_api.py`)

- Travel time is separate from distance. With `useTraffic` (haversine metric only) edges that pass a junction
  with a congestion forecast are slowed down; the response reports `totalTravelTime` and `trafficApplied`.
- Stop priorities 1–5 and one objective used by every part of the solver: distance + priority-weighted arrival
  time + a cost per vehicle. `maxVehicles` caps the plan.
- `POST /routes/replan`: vehicles that are already on the road (position, time, used capacity, remaining
  stops) plus new stops. New stops are inserted where it is cheapest and feasible; stops that fit nowhere are
  returned in `unassigned` with a reason; stops that can no longer meet their window are kept and flagged
  `late`; vehicle ids are stable.
- The default path (no traffic, all priorities 1) returns exactly the plans it returned before. This is pinned
  by a regression test whose baseline was produced by the unchanged solver.
- Measured: 150 stops take 5–7 s in typical cases, 16–20 s in the worst case (no demand, one long route).
  Without the vehicle cost, priorities sent out 8–10 vehicles where the plain plan used 1–2; with the default
  cost the plan stays within one vehicle of it and urgent stops are still reached at least twice as early.

### Anomalies (`AI/Domain/Algorithms/conformal.py`, `traffic_anomaly.py`, `typical_profile.py`, decision-service)

- Traffic: an online conformal test per junction replaces the rule that used one constant spread for all
  junctions. Evaluation on injected anomalies (June 2017, 20 seeds, settings chosen on March–May):

  | Measure | Earlier rule | Conformal |
  | :--- | ---: | ---: |
  | False alarms per junction per day | 0.279 | 0.204 (lower in 20 of 20 seeds) |
  | Coverage of the 95 % interval | 73.4 % | 96.6 % |
  | F1 | 0.327 | 0.346 (difference within seed variation) |
  | Event recall | 0.552 | 0.527 (within seed variation) |

  The gain is fewer false alarms and an interval that really is a 95 % interval. Detection is not better
  overall: small surges (×1.5) are found less often, large ones (×3) more often.
- Electricity: the AI service publishes the household's typical consumption for the target half hour; the
  decision service also rates a prediction against it (HIGH at 2×, CRITICAL at 3×), with an absolute floor
  and a cooldown. Measured on 30 households: with the floor first proposed (0.5 kWh) the rule produced 23
  times the alert volume, so the default floor is 1.5 kWh (1.47 times the volume; the rule then adds about one
  alert per household in 47 days).
- Traffic anomaly alerts are linked with reported incidents: open incidents within 1 km of the junction are
  counted, the count is appended to the alert and the alert becomes CRITICAL. The lookup has a 1.5 s timeout,
  no retries, and never blocks the alert.

### Living system (`AI/Orchestration/forecast_monitor.py`, decision-service, frontend)

- Live forecast quality: on truly paired readings the service compares the model's error with the error of
  the naive forecast (next value = last value) and exposes seven `ai_forecast_*` metrics on `/metrics`, with a
  Prometheus scrape job and a Grafana dashboard.
- Automatic fallback to the naive forecast, with its own 95 % interval, hysteresis and a hold period. It is
  **off by default**; with it off, published events are byte-identical to before (checked on 17,356 traffic
  and 89,242 electricity events).
- Electricity alerts end with a comparison against the household's typical level
  ("That is 80 % above the typical 1.11 kWh for this time of day").
- Forecast chart: two read-only endpoints in the decision service and a panel in the Analytics tab of the
  frontend (inline SVG, no new dependency). Household forecasts are served to administrators only.

### Forecasting experiments (`AI/Experiments/`, full tables in `AI/Experiments/RESULTS.md`)

One protocol, one step ahead, every candidate scored on the same rows; three seeds and a block bootstrap over
test days.

| Candidate | Traffic MAE (junctions 1–3) | Electricity MAE (28 households) | Time per prediction (1 CPU thread) |
| :--- | ---: | ---: | :--- |
| Naive (last value) | 4.73 | 0.101 | – |
| Shipped weights | 5.89 | 0.200 | 0.3 ms |
| XGBoost, global, rich features | 2.82 | 0.077 | 0.3–2 ms |
| LSTM | 2.81 | 0.075 | 0.4–0.5 ms |
| PatchTST-style | 2.67 | 0.078 | 0.3–0.4 ms |
| TiDE-style | 2.72 | 0.079 | 0.1 ms |
| EffiCANet-style | 2.71 | 0.081 | 1.3–1.5 ms |
| DLinear | 2.92 | 0.088 | < 0.1 ms |
| Chronos-Bolt, zero-shot | 2.81 | 0.078 | 120–180 ms |
| Chronos-2, zero-shot | 2.72 | 0.074 (not a clean test) | 125–170 ms |

- Both shipped models are worse than repeating the last value. The electricity model beats the naive forecast
  in 2 of 28 households; the traffic model fails on junction 1, whose level tripled in two years.
- A global XGBoost with day and week lags and a target scaled by the trailing weekly level cuts the error of
  the shipped models by 52 % (traffic) and 62 % (electricity). **It is the recommended replacement for both.**
- Neural models add 2.5 % (LSTM, electricity) and 4–5 % (PatchTST-style, EffiCANet-style on traffic, one test
  month). No neural model wins both tasks; not worth a PyTorch dependency in the service on its own.
- Chronos-2 matches the best trained models on traffic without training, at about 400 times the inference
  cost. Its electricity number is not a fair test: Low Carbon London is in its pretraining corpus.
- No trained model beats the naive forecast for household MAC000018.

## 3. What changed in the architecture

The three layers (Orchestration, Execution, Domain) are unchanged. New within them:

- The service now keeps state in memory per household / junction (reading history, detector calibration,
  typical profile, error windows). It is bounded, updated only after a successful publish, and lost on restart.
- The tasks are linked: route planning reads the latest traffic forecasts.
- Two offline packages, `AI/Evaluation` and `AI/Experiments`, are excluded from the service image.
- New interfaces: `POST /routes/replan`, `GET /metrics`, `GET /decision/households[...]`; additive, nullable
  fields in `predictions.generated` and `traffic.predictions.generated`.

`docs/AI Component v2.docx` describes the component as built, with an updated diagram.

## 4. Behaviour that changes with default settings

To be confirmed before this goes to `main`:

1. The relative electricity rule is on by default (`app.decision.relative.enabled`), so some new alerts appear
   without any configuration change.
2. The traffic detector is conformal by default, so different readings are flagged than before.
3. `traffic.predictions.generated` can carry an `observation` with null bounds where it used to be `null`.
4. Electricity alert messages are longer (comparison with the typical level).

## 5. Review findings

Fixed:
- `/ai/routes/replan` did not count vehicles against the size limit; a request with thousands of idle
  vehicles could exhaust the memory of the process that also runs the Kafka consumers. Vehicles now count and
  lists are capped at validation.
- Infinite and NaN numbers in route requests are rejected (422) instead of causing a 500.
- Gateway user rules deny paths with dot segments, which could otherwise match a user prefix and resolve to an
  admin-only path behind the gateway.
- Household forecasts were readable by every signed-in user; they are admin-only now. Showing a resident their
  own household needs a user-to-household link that the system does not have.

Open, recorded as known limitations:
- `maxVehicles`: with a tight but feasible limit the solver may answer "no plan", because plans over the limit
  are discarded rather than repaired. Re-planning has no cap on new vehicles.
- The traffic forecast used for routes does not age; the data is replayed history.
- Every traffic anomaly alert fetches the whole incident list (`/incidents/all`).
- The new `ai-service` scrape job is not checked by the CI observability check.
- The electricity fallback must stay off until the decision rule on the upper bound is revisited: the honest
  interval of the naive forecast is wider (0.79 kWh against 0.27 kWh), and alert-level forecasts would rise
  from 105 to 6,999 on the same readings. For traffic the fallback would never be recommended (the model wins
  on three of four junctions).
- Under fallback the end of a multi-hour jam is reported as a DROP.

## 6. Verification

| Check | Result |
| :--- | :--- |
| `pytest AI/Tests` | 421 passed (395 passed, 2 files skipped without PyTorch, as in CI) |
| `ruff check AI` (default rules) | clean |
| `./mvnw -pl services/api-gateway test` | 26 passed |
| `./mvnw -pl services/decision-service test` | 83 passed, including the Spring context test |
| frontend `npm run lint`, `npm test`, `npm run build` | clean, 200 passed, builds |

Not verified:
- The whole system in docker-compose (needs the private configuration repository). In particular the mTLS
  call from the decision service to the incident service, the Prometheus scrape of the AI service, and the
  Grafana dashboard were only checked structurally.
- Lighthouse and the offline / PWA end-to-end suites. The responsive suite passed on system Chrome, not on the
  Chromium used in CI. `npm ci` needs npm 11 with the current lock file.
- SonarCloud: the duplication and security gates only run after a push.

## 7. Decisions for the project owner

1. Replace the shipped weights with the global XGBoost (retrain with the training scripts, then swap)?
2. Relative-rule floor: 1.5 kWh (about one extra alert per household in 47 days) or 1.0 kWh with a 24 h
   cooldown (about one a week, 4.1 times the alert volume)?
3. Confirm the four default behaviour changes of section 4, or switch any of them off by default.
4. How this goes to `main`: one pull request or one per stream (the streams merge cleanly in the order
   routes, anomalies, living system, experiments, on top of the shared foundation).
5. The metric behind requirement A4 ("about 75 %"): a proposal is skill against the naive forecast together
   with the coverage of the 95 % interval.

## 8. Notes

- The machine rebooted once during the work under a load average of about 86, caused by parallel jobs of
  several streams. After that every stream ran one heavy job at a time on four threads. No work was lost.
- Scratch that can be deleted: the worktrees under `../cfp-worktrees/` (the experiments worktree holds a
  2.8 GB virtualenv with the Chronos weights) and `AI/Experiments/runs/` there.
