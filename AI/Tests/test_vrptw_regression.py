"""
Plans of the default path (no traffic, all priorities 1, every route starting at
the depot at time 0) must not change. vrptw_baseline.json was produced by the
solver as it was before travel times, priorities and re-planning were added:

    python -m AI.Tests.test_vrptw_regression

Run that only when a change of the default plans is intended.
"""

import json
import random
import sys
from pathlib import Path

import pytest

from AI.Domain.Algorithms.VRPTW import Customer, TabuSearch, VRPTW_ACO, euclidean_distance, two_opt
from AI.Orchestration.request_manager import RequestManager
from AI.Orchestration.routes_api import RouteOptimizationRequest, optimize_routes

BASELINE_PATH = Path(__file__).with_name("vrptw_baseline.json")

CONFIG = {
    "vehicle_capacity": 50,
    "n_ants": 10,
    "iterations": 15,
    "evaporation": 0.5,
    "alpha": 1.0,
    "beta": 2.0,
    "coef_urgency": 2.0,
    "tabu_max_iterations": 30,
    "tabu_tenure": 10,
    "stagnation_limit": 3,
    "seed": 7,
}

# name -> (customers, seed of the instance, tight time windows, config overrides)
SOLVER_CASES = {
    "loose_20": (20, 1, False, {}),
    "tight_30": (30, 1, True, {}),
    "many_routes_40": (40, 2, False, {"vehicle_capacity": 30}),
    "tight_60_late_tabu": (60, 3, True, {"seed": 11, "iterations": 25, "stagnation_limit": 10}),
    "tight_25_tabu_every_iteration": (25, 4, True, {"seed": 3, "stagnation_limit": 0}),
    "single_route_35": (35, 5, False, {"vehicle_capacity": 1000, "seed": 5}),
}

API_FIELDS = ("totalDistance", "vehiclesUsed")
ROUTE_FIELDS = ("vehicle", "distance", "load")
STOP_FIELDS = ("customerId", "arrivalTime", "departureTime")


def depot():
    return Customer(0, 50, 50, 0, 0, 10_000, 0)


def instance(n, seed, tight_windows):
    rng = random.Random(seed)
    customers = []

    for i in range(1, n + 1):
        ready = rng.randint(0, 200) if tight_windows else 0
        due = ready + rng.randint(150, 400) if tight_windows else 10_000
        customers.append(
            Customer(i, rng.uniform(0, 100), rng.uniform(0, 100), rng.randint(1, 10), ready, due, 5)
        )

    return customers


def ids(routes):
    return [[node.id for node in route] for route in routes]


def solver_plan(name):
    n, seed, tight_windows, overrides = SOLVER_CASES[name]
    routes, cost = VRPTW_ACO(depot(), instance(n, seed, tight_windows), {**CONFIG, **overrides}, euclidean_distance).run()

    return {"routes": ids(routes), "cost": cost}


def construction_only(n, seed, tight_windows):
    """A plan straight from one ant, so the local searches below have something to improve."""
    config = {**CONFIG, "iterations": 1, "n_ants": 1, "stagnation_limit": 10}
    routes, _ = VRPTW_ACO(depot(), instance(n, seed, tight_windows), config, euclidean_distance).run()

    return routes


def tabu_plan():
    routes = construction_only(30, 6, True)

    return {"routes": ids(TabuSearch(max_iterations=40, tabu_tenure=5).optimize(routes, CONFIG["vehicle_capacity"]))}


def two_opt_plan():
    rng = random.Random(8)
    customers = instance(18, 7, False)
    rng.shuffle(customers)

    return {"route": ids([two_opt([depot(), *customers, depot()], capacity=1000)])[0]}


def api_requests():
    rng = random.Random(21)

    euclidean = [
        {
            "id": f"c{i}", "x": rng.uniform(-20, 20), "y": rng.uniform(-20, 20), "demand": rng.randint(1, 9),
            "readyTime": rng.randint(0, 30), "dueTime": rng.randint(120, 300), "serviceTime": 2,
        }
        for i in range(24)
    ]

    haversine = [
        {"id": f"h{i}", "x": 19.45 + rng.uniform(-0.08, 0.08), "y": 51.76 + rng.uniform(-0.05, 0.05), "demand": 3}
        for i in range(14)
    ]

    return {
        "euclidean_windows": {"depot": {"x": 0, "y": 0}, "customers": euclidean, "vehicleCapacity": 40, "seed": 4},
        "haversine": {
            "depot": {"x": 19.45, "y": 51.76}, "customers": haversine, "vehicleCapacity": 15,
            "metric": "haversine", "seed": 9,
        },
    }


def api_plan(manager, payload):
    response = optimize_routes(manager, RouteOptimizationRequest(**payload)).model_dump()

    return {
        **{field: response[field] for field in API_FIELDS},
        "routes": [
            {
                **{field: route[field] for field in ROUTE_FIELDS},
                "stops": [{field: stop[field] for field in STOP_FIELDS} for stop in route["stops"]],
            }
            for route in response["routes"]
        ],
    }


def snapshot():
    manager = RequestManager()

    return {
        "solver": {name: solver_plan(name) for name in SOLVER_CASES},
        "tabu": tabu_plan(),
        "two_opt": two_opt_plan(),
        "api": {name: api_plan(manager, payload) for name, payload in api_requests().items()},
    }


@pytest.fixture(scope="module")
def baseline():
    return json.loads(BASELINE_PATH.read_text())


@pytest.mark.parametrize("name", SOLVER_CASES)
def test_solver_returns_the_same_plan_as_before(baseline, name):
    assert solver_plan(name) == baseline["solver"][name]


def test_tabu_search_returns_the_same_plan_as_before(baseline):
    assert tabu_plan() == baseline["tabu"]


def test_two_opt_returns_the_same_route_as_before(baseline):
    assert two_opt_plan() == baseline["two_opt"]


@pytest.mark.parametrize("name", ["euclidean_windows", "haversine"])
def test_endpoint_returns_the_same_plan_as_before(baseline, name):
    assert api_plan(RequestManager(), api_requests()[name]) == baseline["api"][name]


if __name__ == "__main__":
    BASELINE_PATH.write_text(json.dumps(snapshot(), indent=1) + "\n")
    sys.stdout.write(f"written {BASELINE_PATH}\n")
