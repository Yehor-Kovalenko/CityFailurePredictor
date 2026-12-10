import time

import pytest
from pydantic import ValidationError

from AI.Domain.Algorithms.VRPTW import InfeasibleInstanceError
from AI.Execution.Inference.inference_vrp import OBJECTIVE_DEFAULTS
from AI.Orchestration.request_manager import RequestManager
from AI.Orchestration.routes_api import RouteReplanRequest, replan_routes
from AI.Tests.test_routes_api import app, forecasts, post  # noqa: F401  (app is a fixture)


@pytest.fixture(scope="module")
def manager():
    return RequestManager()


def stop(name, x, y, **extra):
    return {"id": name, "x": x, "y": y, **extra}


def vehicle(name, x, y, *stops, at=100.0, load=0):
    return {
        "vehicleId": name, "position": {"x": x, "y": y}, "availableAt": at, "load": load,
        "remainingStops": list(stops),
    }


def request(vehicles=(), new=(), **extra):
    payload = {
        "depot": {"x": 0, "y": 0}, "now": 100.0, "vehicleCapacity": 20,
        "vehicles": list(vehicles), "newCustomers": list(new), **extra,
    }

    return RouteReplanRequest(**payload)


def replan(manager, *args, **kwargs):
    return replan_routes(manager, request(*args, **kwargs))


def order(response):
    return {route.vehicleId: [s.customerId for s in route.stops] for route in response.routes}


def stops_of(response):
    return {s.customerId: s for route in response.routes for s in route.stops}


# ----------------------------
# Vehicles that are on the road
# ----------------------------
def test_vehicle_goes_on_from_its_position_at_the_time_it_is_free(manager):
    response = replan(manager, [vehicle("crew-1", 10, 0, stop("a", 10, 5, serviceTime=2), stop("b", 0, 5), at=130.0)])

    route = response.routes[0]

    assert (route.vehicle, route.vehicleId) == (1, "crew-1")
    assert [(s.customerId, s.arrivalTime, s.departureTime) for s in route.stops] == [("a", 135.0, 137.0), ("b", 147.0, 147.0)]

    # only what is still to be driven: position -> a -> b -> depot
    assert route.distance == response.totalDistance == response.totalTravelTime == 5 + 10 + 5
    assert response.vehiclesUsed == 1
    assert response.unassigned == []


def test_vehicle_without_remaining_stops_is_returned_empty(manager):
    response = replan(manager, [vehicle("busy", 10, 0, stop("a", 10, 5)), vehicle("idle", 3, 4)])

    idle = response.routes[1]

    assert (idle.vehicleId, idle.stops, idle.distance) == ("idle", [], 5.0)
    assert response.vehiclesUsed == 1
    assert response.totalDistance == pytest.approx(5 + 125 ** 0.5 + 5)


def test_request_without_anything_to_do_gives_an_empty_plan(manager):
    response = replan(manager)

    assert (response.routes, response.unassigned, response.totalDistance, response.vehiclesUsed) == ([], [], 0.0, 0)


# ----------------------------
# New customers
# ----------------------------
def test_new_customer_goes_to_the_cheapest_place_of_a_route(manager):
    north = vehicle("north", 0, 50, stop("n1", 0, 60), stop("n2", 0, 70))
    east = vehicle("east", 50, 0, stop("e1", 60, 0), stop("e2", 70, 10))

    response = replan(manager, [north, east], new=[stop("new", 65, 1)])

    assert order(response) == {"north": ["n1", "n2"], "east": ["e1", "new", "e2"]}
    assert response.unassigned == []
    assert response.totalDistance == pytest.approx(
        (10 + 10 + 70) + (10 + 26 ** 0.5 + 106 ** 0.5 + 5000 ** 0.5)
    )


def test_new_customer_gets_a_new_vehicle_from_the_depot_when_no_vehicle_on_the_road_makes_it(manager):
    far = vehicle("far", 100, 0, stop("f1", 110, 0))
    soon = stop("soon", 0, 5, dueTime=110, serviceTime=1)

    response = replan(manager, [far], new=[soon])

    assert order(response) == {"far": ["f1"], "new-1": ["soon"]}

    new = response.routes[1]

    # a new vehicle leaves the depot at `now`
    assert (new.vehicle, new.stops[0].arrivalTime, new.stops[0].departureTime, new.distance) == (2, 105.0, 106.0, 10.0)
    assert response.vehiclesUsed == 2

    kept_out = replan(manager, [far], new=[soon], allowNewVehicles=False)
    assert order(kept_out) == {"far": ["f1"]}
    assert [(u.customerId, u.reason) for u in kept_out.unassigned] == [("soon", "time_window")]


def test_vehicle_on_the_road_is_preferred_while_the_detour_is_shorter_than_a_trip_from_the_depot(manager):
    far = vehicle("far", 100, 0, stop("f1", 110, 0))

    assert order(replan(manager, [far], new=[stop("any-time", 0, 5)])) == {"far": ["f1", "any-time"]}


def test_new_vehicle_ids_do_not_repeat_an_id_of_the_request(manager):
    response = replan(
        manager, [vehicle("new-1", 100, 0, stop("f1", 110, 0))],
        new=[stop("a", 0, 5, dueTime=106), stop("b", 0, -5, dueTime=106)],
    )

    assert order(response) == {"new-1": ["f1"], "new-2": ["a"], "new-3": ["b"]}


def test_capacity_already_used_counts_against_new_stops(manager):
    # 12 of 20 used and 5 more promised: 3 left
    loaded = vehicle("loaded", 10, 0, stop("a", 10, 10, demand=5), load=12)

    fits = replan(manager, [loaded], new=[stop("small", 10, 5, demand=3)], allowNewVehicles=False)
    assert order(fits) == {"loaded": ["small", "a"]}
    assert fits.routes[0].load == 20

    too_much = replan(manager, [loaded], new=[stop("big", 10, 5, demand=4)], allowNewVehicles=False)
    assert order(too_much) == {"loaded": ["a"]}
    assert too_much.routes[0].load == 17
    assert [(u.customerId, u.reason) for u in too_much.unassigned] == [("big", "capacity")]

    other_vehicle = replan(manager, [loaded], new=[stop("big", -15, 0, demand=4)])
    assert order(other_vehicle) == {"loaded": ["a"], "new-1": ["big"]}
    assert other_vehicle.routes[1].load == 4


def test_customer_that_fits_nowhere_is_returned_with_the_reason(manager):
    crew = vehicle("crew", 10, 0, stop("a", 20, 0, demand=15))

    response = replan(
        manager, [crew],
        new=[
            stop("heavy", 12, 0, demand=25),
            stop("closed", 12, 50, dueTime=101),
            stop("fine", 12, 0, demand=5),
        ],
    )

    assert {u.customerId: u.reason for u in response.unassigned} == {"heavy": "capacity", "closed": "time_window"}
    assert order(response)["crew"] == ["fine", "a"]

    nobody = replan(manager, new=[stop("fine", 12, 0)], allowNewVehicles=False)
    assert [(u.customerId, u.reason) for u in nobody.unassigned] == [("fine", "no_vehicle")]
    assert nobody.routes == []


def test_reason_is_the_time_window_when_a_vehicle_has_room_but_cannot_be_there_in_time(manager):
    # `full` is next door but has no room; `far` has room but arrives at 160, after the window
    full = vehicle("full", 10, 0, stop("a", 10, 1, demand=20))
    far = vehicle("far", 60, 0)

    response = replan(manager, [full, far], new=[stop("soon", 10, 2, demand=1, dueTime=120)], allowNewVehicles=False)

    assert [(u.customerId, u.reason) for u in response.unassigned] == [("soon", "time_window")]


def test_new_customer_must_not_make_a_remaining_stop_late(manager):
    crew = vehicle("crew", 10, 0, stop("a", 20, 0, dueTime=111))

    response = replan(manager, [crew], new=[stop("detour", 15, 5)], allowNewVehicles=False)

    assert order(response) == {"crew": ["a", "detour"]}
    assert not stops_of(response)["a"].late


# ----------------------------
# Remaining stops
# ----------------------------
def test_remaining_stops_stay_as_given_when_nothing_is_cheaper(manager):
    north = vehicle("north", 0, 10, stop("n1", 0, 20), stop("n2", 0, 30))
    east = vehicle("east", 10, 0, stop("e1", 20, 0), stop("e2", 30, 0))

    assert order(replan(manager, [north, east])) == {"north": ["n1", "n2"], "east": ["e1", "e2"]}


def test_remaining_stop_moves_to_another_vehicle_when_that_shortens_the_plan(manager):
    north = vehicle("north", 0, 10, stop("n1", 0, 20), stop("stray", 31, 1))
    east = vehicle("east", 10, 0, stop("e1", 20, 0), stop("e2", 30, 0))

    as_given = (10 + (31 ** 2 + 19 ** 2) ** 0.5 + (31 ** 2 + 1) ** 0.5) + (10 + 10 + 30)

    response = replan(manager, [north, east])

    assert order(response) == {"north": ["n1"], "east": ["e1", "e2", "stray"]}
    assert response.totalDistance < as_given


def test_remaining_stops_of_a_route_are_put_into_a_shorter_order(manager):
    crew = vehicle("crew", 0, 0, stop("far", 30, 0), stop("near", 10, 0), stop("middle", 20, 0), stop("back", 0, 5))

    assert order(replan(manager, [crew])) == {"crew": ["near", "middle", "far", "back"]}


def test_remaining_stop_does_not_move_when_that_would_break_its_time_window(manager):
    def plan(**window):
        # `north` has no room for the stops of `east`, which is free too late for a window that ends at 200
        north = vehicle("north", 0, 50, stop("n1", 0, 60), stop("stray", 61, 1, **window), load=15)
        east = vehicle("east", 50, 0, stop("e1", 60, 0, demand=10), stop("e2", 70, 0, demand=10), at=195.0)

        return order(replan(manager, [north, east]))

    assert plan() == {"north": ["n1"], "east": ["e1", "e2", "stray"]}
    assert plan(dueTime=200) == {"north": ["n1", "stray"], "east": ["e1", "e2"]}


# ----------------------------
# Late stops
# ----------------------------
def test_stop_that_can_no_longer_be_on_time_is_kept_and_marked_late(manager):
    crew = vehicle(
        "crew", 0, 0,
        stop("first", 30, 0), stop("missed", 10, 0, dueTime=120), stop("after", 20, 0),
        at=110.0,
    )

    response = replan(manager, [crew])
    stops = stops_of(response)

    # `first` and `missed` stay in the given order although the other way round would be shorter and on time
    assert order(response) == {"crew": ["first", "missed", "after"]}
    assert {name: s.late for name, s in stops.items()} == {"first": False, "missed": True, "after": False}
    assert stops["missed"].arrivalTime == 160.0


def test_new_customer_is_only_planned_behind_a_late_stop(manager):
    crew = vehicle("crew", 0, 0, stop("missed", 30, 0, dueTime=100), stop("after", 30, 10))

    response = replan(manager, [crew], new=[stop("on-the-way", 15, 0)], allowNewVehicles=False)

    assert order(response) == {"crew": ["missed", "after", "on-the-way"]}
    assert stops_of(response)["missed"].late
    assert stops_of(response)["missed"].arrivalTime == 130.0


def test_late_stop_at_the_end_leaves_the_vehicle_open_for_new_stops(manager):
    crew = vehicle("crew", 0, 0, stop("missed", 30, 0, dueTime=100, demand=4), load=10)

    response = replan(
        manager, [crew], new=[stop("fits", 20, 0, demand=6), stop("too-much", 10, 0, demand=7)], allowNewVehicles=False
    )

    assert order(response) == {"crew": ["missed", "fits"]}
    assert response.routes[0].load == 20
    assert [(u.customerId, u.reason) for u in response.unassigned] == [("too-much", "capacity")]


# ----------------------------
# Priorities and traffic
# ----------------------------
def test_urgent_new_customer_is_served_before_the_stops_that_can_wait(manager):
    crew = vehicle("crew", 0, 0, stop("a", 10, 0), stop("b", 20, 0), stop("c", 30, 0))

    plain = replan(manager, [crew], new=[stop("new", 30, 5)], allowNewVehicles=False)
    urgent = replan(manager, [crew], new=[stop("new", 30, 5, priority=5)], allowNewVehicles=False)

    assert order(plain) == {"crew": ["a", "b", "c", "new"]}
    assert plain.objective == plain.totalDistance

    position = order(urgent)["crew"].index("new")
    assert position < 3
    assert stops_of(urgent)["new"].priority == 5
    assert urgent.objective == pytest.approx(
        urgent.totalDistance + OBJECTIVE_DEFAULTS["priority_weight"] * 4 * stops_of(urgent)["new"].arrivalTime
    )


def test_new_vehicle_is_charged_in_the_objective_but_a_vehicle_on_the_road_is_not(manager):
    # `far` is busy until 500 and would reach the urgent stop at 620; a new vehicle is there at 105
    far = vehicle("far", 100, 0, stop("f1", 110, 0), at=500.0)

    response = replan(manager, [far], new=[stop("urgent", 0, 5, priority=5)])

    assert order(response) == {"far": ["f1"], "new-1": ["urgent"]}

    mean_round_trip = 2 * (110 + 5) / 2
    assert response.totalDistance == 10 + 110 + 10
    assert response.objective == pytest.approx(
        response.totalDistance
        + OBJECTIVE_DEFAULTS["priority_weight"] * 4 * 105
        + OBJECTIVE_DEFAULTS["vehicle_cost_round_trips"] * mean_round_trip
    )

    # while the wait is worth less than a vehicle, the urgent stop joins the route that exists
    sooner = vehicle("far", 100, 0, stop("f1", 110, 0), at=150.0)
    assert order(replan(manager, [sooner], new=[stop("urgent", 0, 5, priority=5)])) == {"far": ["f1", "urgent"]}


def test_traffic_slows_the_remaining_route_down(manager):
    # the depot of test_routes_api: junction 1 lies between `position` and the stop
    junction_lon, lat = 19.4559, 51.7592
    payload = {
        "depot": {"x": junction_lon - 0.02, "y": lat}, "metric": "haversine", "now": 10.0,
        "vehicles": [vehicle("crew", junction_lon - 0.01, lat, stop("east", junction_lon + 0.02, lat), at=10.0)],
    }

    latest = forecasts(junction_1=1.5)

    free = replan_routes(manager, RouteReplanRequest(**payload), latest)
    assert latest.calls == 0

    jammed = replan_routes(manager, RouteReplanRequest(**payload, useTraffic=True), latest)
    assert latest.calls == 1

    assert not free.trafficApplied and jammed.trafficApplied
    assert jammed.totalDistance == free.totalDistance
    assert jammed.totalTravelTime == pytest.approx(2 * free.totalTravelTime)
    assert jammed.routes[0].stops[0].arrivalTime - 10 == pytest.approx(2 * (free.routes[0].stops[0].arrivalTime - 10))

    with pytest.raises(ValidationError, match="haversine"):
        RouteReplanRequest(**{**payload, "metric": "euclidean"}, useTraffic=True)


# ----------------------------
# Determinism, bad input
# ----------------------------
def busy_day(new_customers=12):
    vehicles = [
        vehicle(
            f"crew-{v}", 10 * v, 5,
            *(stop(f"r{v}-{i}", (v * 17 + i * 29) % 60 - 30, (v * 31 + i * 13) % 50 - 25, demand=2) for i in range(6)),
            at=100.0 + v, load=v,
        )
        for v in range(4)
    ]
    new = [
        stop(f"n{i}", (i * 41) % 70 - 35, (i * 19) % 60 - 30, demand=1 + i % 3, priority=1 + (i % 4 == 0) * 3)
        for i in range(new_customers)
    ]

    return {"vehicles": vehicles, "new": new}


def test_same_request_gives_the_same_plan(manager):
    first = replan(manager, **busy_day())
    second = replan(manager, **busy_day())
    with_seed = replan(manager, **busy_day(), seed=5)

    assert first == second == with_seed
    assert sorted(stops_of(first)) == sorted([s["id"] for v in busy_day()["vehicles"] for s in v["remainingStops"]] + [s["id"] for s in busy_day()["new"]])
    assert all(route.load <= 20 for route in first.routes)


@pytest.mark.parametrize("change, message", [
    ({"vehicles": [vehicle("crew", 1, 1, stop("a", 2, 2, demand=9), load=12)]}, "crew"),
    ({"vehicles": [vehicle("crew", 1, 1, stop("a", 2, 2))], "new": [stop("a", 3, 3)]}, "unique"),
    ({"new": [stop(f"n{i}", i, i) for i in range(151)]}, "Too many customers"),
])
def test_request_that_cannot_be_planned_is_rejected(manager, change, message):
    with pytest.raises(InfeasibleInstanceError, match=message):
        replan(manager, **change)


@pytest.mark.parametrize("payload", [
    {"vehicles": [vehicle("crew", 1, 1, at=99.0)]},
    {"vehicles": [vehicle("crew", 1, 1), vehicle("crew", 2, 2)]},
    {"vehicles": [vehicle("crew", 1, 1, load=-1)]},
    {"newCustomers": [stop("a", 1, 1, priority=6)]},
    {"now": None},
])
def test_invalid_requests_fail_validation(payload):
    with pytest.raises(ValidationError):
        RouteReplanRequest(**{"depot": {"x": 0, "y": 0}, "now": 100.0, **payload})


def test_customers_that_can_never_be_served_do_not_hang_the_request(manager):
    hopeless = [stop(f"n{i}", (i * 41) % 70 - 35, (i * 19) % 60 - 30, dueTime=50) for i in range(100)]
    crews = busy_day(0)["vehicles"]

    started = time.perf_counter()
    response = replan(manager, crews, new=hopeless)

    assert time.perf_counter() - started < 20
    assert {u.reason for u in response.unassigned} == {"time_window"}
    assert len(response.unassigned) == 100
    assert len(response.routes) == 4


# ----------------------------
# Endpoint
# ----------------------------
def test_replan_endpoint_answers_over_http(app):  # noqa: F811
    payload = {
        "depot": {"x": 0, "y": 0}, "metric": "euclidean", "now": 120.0, "vehicleCapacity": 20,
        "useTraffic": False, "allowNewVehicles": True,
        "vehicles": [
            {"vehicleId": "crew-1", "position": {"x": 10, "y": 0}, "availableAt": 125.0, "load": 12,
             "remainingStops": [stop("a", 20, 0, demand=5)]},
        ],
        "newCustomers": [stop("b", 15, 0, demand=3), stop("c", 0, 5, demand=30)],
    }

    status, answer = post(app, "/routes/replan", payload)

    assert status == 200
    assert answer["unassigned"] == [{"customerId": "c", "reason": "capacity"}]
    assert answer["routes"] == [{
        "vehicle": 1, "vehicleId": "crew-1", "distance": 30.0, "load": 20.0,
        "stops": [
            {"customerId": "b", "arrivalTime": 130.0, "departureTime": 130.0, "priority": 1, "late": False},
            {"customerId": "a", "arrivalTime": 135.0, "departureTime": 135.0, "priority": 1, "late": False},
        ],
    }]
    assert {key: answer[key] for key in ("totalDistance", "totalTravelTime", "objective", "trafficApplied", "vehiclesUsed")} == {
        "totalDistance": 30.0, "totalTravelTime": 30.0, "objective": 30.0, "trafficApplied": False, "vehiclesUsed": 1,
    }


def test_replan_endpoint_answers_422_for_a_request_that_cannot_be_planned(app):  # noqa: F811
    overloaded = {
        "depot": {"x": 0, "y": 0}, "now": 0, "vehicleCapacity": 10,
        "vehicles": [vehicle("crew", 1, 1, stop("a", 2, 2, demand=9), load=5)],
    }

    status, answer = post(app, "/routes/replan", overloaded)

    assert status == 422
    assert "crew" in answer["detail"]

    status, _ = post(app, "/routes/replan", {**overloaded, "useTraffic": True})
    assert status == 422


def test_vehicles_count_towards_the_size_limit(manager):
    idle = [vehicle(f"v{i}", i, 0) for i in range(151)]

    started = time.perf_counter()
    with pytest.raises(InfeasibleInstanceError, match="Too many"):
        replan(manager, vehicles=idle)

    assert time.perf_counter() - started < 2


def test_absurd_number_of_vehicles_is_rejected_by_validation():
    idle = [vehicle(f"v{i}", 0, 0) for i in range(501)]

    with pytest.raises(ValidationError):
        request(vehicles=idle)


@pytest.mark.parametrize("field, value", [
    ("x", float("inf")), ("y", float("nan")), ("serviceTime", float("inf")), ("readyTime", float("inf")),
])
def test_infinite_and_nan_numbers_are_rejected(field, value):
    with pytest.raises(ValidationError):
        request(new=[{**stop("n1", 1, 1), field: value}])


def test_infinite_vehicle_time_is_rejected():
    with pytest.raises(ValidationError):
        request(vehicles=[vehicle("v1", 0, 0, at=float("inf"))])
