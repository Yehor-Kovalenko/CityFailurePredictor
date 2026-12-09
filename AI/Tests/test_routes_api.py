import asyncio
import copy
import json
import random
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from AI.Domain.Algorithms.VRPTW import CongestionTravelTime, InfeasibleInstanceError, haversine_distance, Customer
from AI.Domain.Algorithms.VRPTW import route_schedule
from AI.Execution.Inference.inference_vrp import OBJECTIVE_DEFAULTS, TRAFFIC_DEFAULTS, InferenceRoutesService
from AI.Orchestration.request_manager import Request, RequestManager
from AI.Orchestration.routes_api import RouteOptimizationRequest, optimize_routes


@pytest.fixture(scope="module")
def manager():
    return RequestManager()


def body(customers, **extra):
    return RouteOptimizationRequest(depot={"x": 0, "y": 0}, customers=customers, seed=1, **extra)


def customer(i, x, y, **extra):
    return {"id": f"c{i}", "x": x, "y": y, **extra}


def test_every_customer_is_visited_once_with_consistent_totals(manager):
    customers = [customer(i, x, y, demand=10) for i, (x, y) in enumerate([(1, 0), (2, 0), (0, 3), (-2, 1), (5, 5)])]

    response = optimize_routes(manager, body(customers))

    visited = [stop.customerId for route in response.routes for stop in route.stops]
    assert sorted(visited) == ["c0", "c1", "c2", "c3", "c4"]
    assert response.vehiclesUsed == len(response.routes)
    assert response.totalDistance == pytest.approx(sum(route.distance for route in response.routes))
    assert [route.vehicle for route in response.routes] == list(range(1, len(response.routes) + 1))


def test_capacity_from_request_splits_the_load(manager):
    customers = [customer(i, i + 1, 0, demand=6) for i in range(4)]

    response = optimize_routes(manager, body(customers, vehicleCapacity=12))

    assert response.vehiclesUsed == 2
    assert all(route.load <= 12 for route in response.routes)


def test_stops_respect_time_windows_and_service_time(manager):
    customers = [
        customer(1, 3, 0, readyTime=10, dueTime=20, serviceTime=2),
        customer(2, 6, 0, readyTime=0, dueTime=40, serviceTime=1),
    ]

    response = optimize_routes(manager, body(customers))

    stops = {stop.customerId: stop for route in response.routes for stop in route.stops}
    assert 10 <= stops["c1"].arrivalTime <= 20
    assert stops["c1"].departureTime == stops["c1"].arrivalTime + 2
    assert stops["c2"].arrivalTime <= 40


def test_same_seed_gives_same_answer(manager):
    customers = [customer(i, (i * 7) % 11, (i * 5) % 13, demand=3) for i in range(12)]

    first = optimize_routes(manager, body(customers))
    second = optimize_routes(manager, body(customers))

    assert first == second


def test_haversine_metric_reports_kilometres(manager):
    lodz = customer(1, 19.4560, 51.7592)

    response = optimize_routes(
        manager,
        RouteOptimizationRequest(depot={"x": 21.0122, "y": 52.2297}, customers=[lodz], metric="haversine"),
    )

    assert response.totalDistance == pytest.approx(2 * 118.8, rel=0.02)
    assert haversine_distance(Customer(0, 0, 0, 0, 0, 0, 0), Customer(1, 0, 1, 0, 0, 0, 0)) == pytest.approx(111.2, rel=0.01)


def test_unservable_customer_is_reported(manager):
    with pytest.raises(InfeasibleInstanceError, match="c1"):
        optimize_routes(manager, body([customer(1, 1, 1, demand=500)]))


def test_too_many_customers_are_rejected(manager):
    customers = [customer(i, i, i) for i in range(151)]

    with pytest.raises(InfeasibleInstanceError, match="Too many customers"):
        optimize_routes(manager, body(customers))


@pytest.mark.parametrize("payload", [
    {"depot": {"x": 0, "y": 0}, "customers": []},
    {"depot": {"x": 0, "y": 0}, "customers": [{"id": "a", "x": 1, "y": 1, "demand": -1}]},
    {"depot": {"x": 0, "y": 0}, "customers": [{"id": "a", "x": 1, "y": 1}], "metric": "manhattan"},
    {"depot": {"x": 0, "y": 0}, "customers": [{"id": "a", "x": 1, "y": 1}], "vehicleCapacity": 0},
])
def test_invalid_requests_fail_validation(payload):
    with pytest.raises(ValidationError):
        RouteOptimizationRequest(**payload)


def test_endpoint_turns_infeasible_instance_into_422(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.chdir(Path(__file__).resolve().parents[2])

    from AI import main

    with pytest.raises(HTTPException) as error:
        main.routes_optimize(body([customer(1, 1, 1, demand=500)]))

    assert error.value.status_code == 422
    assert "c1" in error.value.detail

    ok = main.routes_optimize(body([customer(1, 1, 1, demand=5)]))
    assert ok.vehiclesUsed == 1


def post(app, path, payload):
    """One request straight to the ASGI app: (status, decoded JSON body)."""
    content = json.dumps(payload).encode()
    sent = []

    async def receive():
        return {"type": "http.request", "body": content, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "http",
        "method": "POST", "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(content)).encode())],
        "client": ("test", 1), "server": ("test", 80),
    }

    asyncio.run(app(scope, receive, send))

    return sent[0]["status"], json.loads(b"".join(message.get("body", b"") for message in sent[1:]))


@pytest.fixture
def app(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[2])

    from AI import main

    return main.app


def test_optimize_endpoint_answers_over_http(app):
    payload = {"depot": {"x": 0, "y": 0}, "customers": [customer(1, 3, 4, priority=2)], "seed": 1}

    status, answer = post(app, "/routes/optimize", payload)

    assert status == 200
    assert answer["routes"][0]["vehicleId"] == "vehicle-1"
    assert answer["routes"][0]["stops"] == [
        {"customerId": "c1", "arrivalTime": 5.0, "departureTime": 5.0, "priority": 2, "late": False}
    ]
    assert answer["totalDistance"] == answer["totalTravelTime"] == 10.0
    assert answer["trafficApplied"] is False


def test_traffic_with_euclidean_metric_is_answered_with_422(app):
    payload = {"depot": {"x": 0, "y": 0}, "customers": [customer(1, 3, 4)], "useTraffic": True}

    status, answer = post(app, "/routes/optimize", payload)

    assert status == 422
    assert "haversine" in json.dumps(answer)

    with pytest.raises(ValidationError, match="haversine"):
        body([customer(1, 3, 4)], useTraffic=True)


# ----------------------------
# Travel times from the traffic forecast
# ----------------------------
# Junction 1 of the traffic config lies at lon 19.4559, lat 51.7592.
JUNCTION_LON, LAT = 19.4559, 51.7592
DEPOT = {"x": JUNCTION_LON - 0.02, "y": LAT}


def forecasts(**ratios):
    """Stands in for TrafficPredictionPipeline.latest_forecasts and counts how often it is read."""
    def read():
        read.calls += 1

        return {
            junction.removeprefix("junction_"): {
                "target_timestamp": "2017-06-30T23:00:00",
                "predicted_vehicles": 100.0,
                "congestion_threshold": 89,
                "congestion_ratio": ratio,
            }
            for junction, ratio in ratios.items()
        }

    read.calls = 0

    return read


def geo_body(customers, **extra):
    return RouteOptimizationRequest(depot=DEPOT, customers=customers, metric="haversine", seed=1, **extra)


def behind_the_junction_and_on_the_free_side():
    """Two urgent stops for one vehicle: `east` is nearer, but the junction lies between it and the depot."""
    return [
        customer("east", JUNCTION_LON + 0.02, LAT, priority=5),
        customer("west", JUNCTION_LON - 0.062, LAT, priority=5),
    ]


def stops_of(response):
    return {stop.customerId: stop for route in response.routes for stop in route.stops}


def test_congested_junction_on_the_way_changes_order_and_arrival_times(manager):
    customers = behind_the_junction_and_on_the_free_side()

    free = optimize_routes(manager, geo_body(customers, maxVehicles=1))
    jammed = optimize_routes(manager, geo_body(customers, maxVehicles=1, useTraffic=True), forecasts(junction_1=1.5))

    assert [stop.customerId for stop in free.routes[0].stops] == ["ceast", "cwest"]
    assert [stop.customerId for stop in jammed.routes[0].stops] == ["cwest", "ceast"]

    # ratio 1.5 is 1.0 above free flow, and k = 1: twice the time on every edge past the junction
    to_east = haversine_distance(Customer(0, DEPOT["x"], LAT, 0, 0, 0, 0), Customer(1, JUNCTION_LON + 0.02, LAT, 0, 0, 0, 0))
    to_west = haversine_distance(Customer(0, DEPOT["x"], LAT, 0, 0, 0, 0), Customer(1, JUNCTION_LON - 0.062, LAT, 0, 0, 0, 0))

    assert stops_of(free)["ceast"].arrivalTime == pytest.approx(to_east)
    assert stops_of(jammed)["cwest"].arrivalTime == pytest.approx(to_west)
    assert stops_of(jammed)["ceast"].arrivalTime == pytest.approx(to_west + 2 * (to_west + to_east))

    assert not free.trafficApplied and jammed.trafficApplied
    assert jammed.totalDistance == pytest.approx(free.totalDistance)
    assert free.totalTravelTime == pytest.approx(free.totalDistance)
    assert jammed.totalTravelTime == pytest.approx(to_west + 2 * (to_west + to_east) + 2 * to_east)


def test_time_windows_are_checked_against_the_slower_travel_time(manager):
    east = customer("east", JUNCTION_LON + 0.02, LAT, dueTime=4)

    assert optimize_routes(manager, geo_body([east])).vehiclesUsed == 1

    with pytest.raises(InfeasibleInstanceError, match="ceast"):
        optimize_routes(manager, geo_body([east], useTraffic=True), forecasts(junction_1=1.5))


def test_schedule_of_the_response_uses_the_travel_time_of_the_solver(manager):
    customers = [
        customer(i, JUNCTION_LON + dx, LAT + dy, readyTime=ready, dueTime=ready + 9, serviceTime=0.5)
        for i, (dx, dy, ready) in enumerate([
            (0.02, 0.0, 0), (0.03, 0.01, 2), (-0.01, 0.015, 0), (0.015, -0.012, 4),
            (-0.04, -0.01, 1), (0.04, 0.002, 6), (0.0, 0.02, 3), (-0.03, 0.02, 5),
        ])
    ]
    latest = forecasts(junction_1=1.4, junction_3=0.9)

    response = optimize_routes(manager, geo_body(customers, useTraffic=True), latest)

    travel_time = CongestionTravelTime.from_forecasts(
        haversine_distance, latest(), manager.traffic_anomaly_service.config["raw"]["junction_locations"],
        **TRAFFIC_DEFAULTS,
    )
    nodes = {c["id"]: Customer(c["id"], c["x"], c["y"], 0, c["readyTime"], c["dueTime"], c["serviceTime"]) for c in customers}
    depot = Customer("depot", DEPOT["x"], DEPOT["y"], 0, 0, 0, 0)
    slowed_down = 0

    for route in response.routes:
        clock, prev = 0.0, depot

        for stop in route.stops:
            node = nodes[stop.customerId]
            slowed_down += travel_time(prev, node) > haversine_distance(prev, node)
            arrival = max(clock + travel_time(prev, node), node.ready)

            assert stop.arrivalTime == arrival <= node.due
            assert stop.departureTime == arrival + node.service

            clock, prev = stop.departureTime, node

    assert slowed_down
    assert sorted(stops_of(response)) == sorted(nodes)
    assert response.totalTravelTime > response.totalDistance


def test_forecasts_are_read_once_per_request(manager):
    customers = behind_the_junction_and_on_the_free_side()
    latest = forecasts(junction_1=1.5)

    optimize_routes(manager, geo_body(customers), latest)
    assert latest.calls == 0

    optimize_routes(manager, geo_body(customers, useTraffic=True), latest)
    assert latest.calls == 1


@pytest.mark.parametrize("latest", [
    None,
    forecasts(),
    forecasts(junction_1=None),
    forecasts(junction_9=2.0),
    forecasts(junction_4=2.0),
])
def test_traffic_is_not_reported_as_applied_when_no_forecast_was_in_reach(manager, latest):
    customers = behind_the_junction_and_on_the_free_side()

    response = optimize_routes(manager, geo_body(customers, useTraffic=True), latest)

    assert not response.trafficApplied
    assert response == optimize_routes(manager, geo_body(customers))


def test_free_flowing_junction_in_reach_counts_as_applied_without_slowing_down(manager):
    customers = behind_the_junction_and_on_the_free_side()

    response = optimize_routes(manager, geo_body(customers, useTraffic=True), forecasts(junction_1=0.2))

    assert response.trafficApplied
    assert response.routes == optimize_routes(manager, geo_body(customers)).routes


# ----------------------------
# Priorities
# ----------------------------
def test_priority_outside_one_to_five_fails_validation():
    for priority in (0, 6, 2.5):
        with pytest.raises(ValidationError):
            body([customer(1, 1, 1, priority=priority)])


def test_objective_is_the_distance_while_every_priority_is_one(manager):
    customers = [customer(i, (i * 7) % 11, (i * 5) % 13, demand=3) for i in range(12)]

    response = optimize_routes(manager, body(customers))

    assert response.objective == response.totalDistance
    assert all(stop.priority == 1 and not stop.late for route in response.routes for stop in route.stops)
    assert [route.vehicleId for route in response.routes] == [f"vehicle-{route.vehicle}" for route in response.routes]


def priority_instance():
    # 6 of 18 stops are urgent
    return [
        customer(i, (i * 37) % 41 - 20, (i * 23) % 37 - 18, demand=2, priority=4 if i % 3 == 0 else 1)
        for i in range(18)
    ]


def mean_urgent_arrival(response):
    arrivals = [stop.arrivalTime for stop in stops_of(response).values() if stop.priority > 1]

    return sum(arrivals) / len(arrivals)


def test_objective_adds_weighted_arrivals_and_vehicles_to_the_distance(manager):
    customers = priority_instance()

    response = optimize_routes(manager, body(customers))

    stops = stops_of(response)
    mean_round_trip = 2 * sum((c["x"] ** 2 + c["y"] ** 2) ** 0.5 for c in customers) / len(customers)

    assert {stop.customerId: stop.priority for stop in stops.values()} == {c["id"]: c["priority"] for c in customers}
    assert response.totalDistance == pytest.approx(sum(route.distance for route in response.routes))
    assert response.objective == pytest.approx(
        response.totalDistance
        + OBJECTIVE_DEFAULTS["priority_weight"] * sum((stop.priority - 1) * stop.arrivalTime for stop in stops.values())
        + OBJECTIVE_DEFAULTS["vehicle_cost_round_trips"] * mean_round_trip * response.vehiclesUsed
    )


def test_urgent_stops_are_reached_earlier_than_without_priorities(manager):
    customers = priority_instance()
    without = [{**c, "priority": 1} for c in customers]

    urgent = optimize_routes(manager, body(customers))
    plain = optimize_routes(manager, body(without))

    plain_arrivals = stops_of(plain)
    plain_mean = sum(plain_arrivals[c["id"]].arrivalTime for c in customers if c["priority"] > 1) / 6

    assert mean_urgent_arrival(urgent) < 0.5 * plain_mean


def test_same_seed_gives_same_answer_with_priorities_and_traffic(manager):
    customers = [
        customer(i, JUNCTION_LON + ((i * 7) % 11 - 5) / 200, LAT + ((i * 5) % 13 - 6) / 300, priority=1 + i % 3)
        for i in range(14)
    ]

    first = optimize_routes(manager, geo_body(customers, useTraffic=True), forecasts(junction_1=1.2))
    second = optimize_routes(manager, geo_body(customers, useTraffic=True), forecasts(junction_1=1.2))

    assert first == second


# ----------------------------
# Default cost of a vehicle
# ----------------------------
def city(stops, seed, scale=1.0, demand=True, urgent_share=0.2):
    """Depot in the middle of a square with a side of 100 * scale; every fifth stop or so is urgent."""
    rng = random.Random(seed)
    depot = Customer("depot", 50 * scale, 50 * scale, 0, 0, float("inf"), 0)
    customers = [
        Customer(
            i, rng.uniform(0, 100) * scale, rng.uniform(0, 100) * scale, rng.randint(1, 10) if demand else 0,
            0, float("inf"), 5 * scale, priority=rng.randint(2, 5) if rng.random() < urgent_share else 1,
        )
        for i in range(stops)
    ]

    return depot, customers


def plan_with(manager, depot, customers, priorities=True, **objective):
    """(vehicles, mean arrival at the urgent stops) with the service's config and the given objective settings."""
    config = copy.deepcopy(manager.routes_service.config)
    config["raw"].setdefault("objective", {}).update(objective)

    if not priorities:
        config["raw"]["objective"]["priority_weight"] = 0.0

    plan = InferenceRoutesService(config).handle_request(Request(
        task="vrp", timestamp=datetime.now(timezone.utc),
        data={"depot": depot, "customers": customers, "options": {"seed": 1}},
    ))

    urgent = [
        arrival
        for route in plan["routes"]
        for customer, arrival, _ in route_schedule(route)
        if customer.priority > 1
    ]

    return len(plan["routes"]), sum(urgent) / len(urgent)


@pytest.mark.parametrize("instance, saved_by_the_cost", [
    ({"stops": 50, "seed": 4, "demand": False}, 3),
    ({"stops": 40, "seed": 3}, 2),
    ({"stops": 40, "seed": 3, "scale": 0.05}, 1),
])
def test_default_vehicle_cost_lets_priorities_add_one_vehicle_at_most(manager, instance, saved_by_the_cost):
    """
    Every vehicle starts at time 0, so the priority term alone is served best
    by many short routes. The default cost of a vehicle (4 average round
    trips) keeps a plan with priorities within one vehicle of the plan without
    them and still halves the time until the urgent stops are reached; without
    the cost the same stops take `saved_by_the_cost` more vehicles. The last
    case is the second on a map twenty times smaller: the cost follows the map.
    """
    depot, customers = city(**instance)

    plain_vehicles, plain_arrival = plan_with(manager, depot, customers, priorities=False)
    vehicles, arrival = plan_with(manager, depot, customers)
    free_vehicles, _ = plan_with(manager, depot, customers, vehicle_cost_round_trips=0.0)

    assert vehicles <= plain_vehicles + 1
    assert arrival < 0.5 * plain_arrival
    assert free_vehicles >= vehicles + saved_by_the_cost


# ----------------------------
# maxVehicles
# ----------------------------
def test_plan_stays_within_max_vehicles(manager):
    customers = priority_instance()

    assert optimize_routes(manager, body(customers)).vehiclesUsed > 1

    limited = optimize_routes(manager, body(customers, maxVehicles=1))

    assert limited.vehiclesUsed == 1
    assert sorted(stops_of(limited)) == sorted(c["id"] for c in customers)


def test_max_vehicles_that_cannot_be_kept_is_answered_with_422(app):
    payload = {
        "depot": {"x": 0, "y": 0}, "vehicleCapacity": 10, "maxVehicles": 2, "seed": 1,
        "customers": [customer(i, i + 1, 0, demand=6) for i in range(4)],
    }

    status, answer = post(app, "/routes/optimize", payload)

    assert status == 422
    assert "2 vehicles" in answer["detail"]

    status, _ = post(app, "/routes/optimize", {**payload, "maxVehicles": 0})
    assert status == 422
