import random

import pytest

from AI.Domain.Algorithms.VRPTW import (
    EPS,
    Ant,
    CongestionTravelTime,
    Customer,
    InfeasibleInstanceError,
    Objective,
    RouteStart,
    TabuSearch,
    VRPTW_ACO,
    euclidean_distance,
    haversine_distance,
    nearest_neighbours,
    replan,
    route_distance,
    route_is_feasible,
    route_schedule,
    two_opt,
    validate_instance,
)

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


def depot():
    return Customer(0, 50, 50, 0, 0, 10_000, 0)


def random_customers(n, seed=1, tight_windows=False):
    rng = random.Random(seed)
    customers = []

    for i in range(1, n + 1):
        ready = rng.randint(0, 200) if tight_windows else 0
        due = ready + rng.randint(150, 400) if tight_windows else 10_000
        customers.append(
            Customer(i, rng.uniform(0, 100), rng.uniform(0, 100), rng.randint(1, 10), ready, due, 5)
        )

    return customers


def solve(customers, **overrides):
    return VRPTW_ACO(depot(), customers, {**CONFIG, **overrides}, euclidean_distance).run()


def assert_valid_solution(routes, customers, capacity, time_fn=euclidean_distance):
    visited = [c.id for route in routes for c in route[1:-1]]

    assert sorted(visited) == sorted(c.id for c in customers)

    for route in routes:
        assert route[0].id == 0 and route[-1].id == 0
        assert route_is_feasible(route, capacity, time_fn)


def test_demand_above_capacity_is_rejected():
    customers = [Customer(1, 10, 10, 5, 0, 1000, 1), Customer(2, 20, 20, 51, 0, 1000, 1)]

    with pytest.raises(InfeasibleInstanceError, match=r"\[2\]"):
        solve(customers)


def test_unreachable_time_window_is_rejected():
    customers = [Customer(1, 10, 10, 5, 0, 1000, 1), Customer(2, 100, 100, 5, 0, 3, 1)]

    with pytest.raises(InfeasibleInstanceError, match=r"\[2\]"):
        solve(customers)


def test_duplicate_ids_are_rejected():
    customers = [Customer(1, 10, 10, 5, 0, 1000, 1), Customer(1, 20, 20, 5, 0, 1000, 1)]

    with pytest.raises(InfeasibleInstanceError):
        solve(customers)


def test_no_customers_gives_empty_plan():
    assert solve([]) == ([], 0.0)


@pytest.mark.parametrize("tight_windows", [False, True])
def test_every_customer_is_served_once_within_constraints(tight_windows):
    customers = random_customers(30, tight_windows=tight_windows)

    routes, cost = solve(customers)

    assert_valid_solution(routes, customers, CONFIG["vehicle_capacity"])
    assert cost == pytest.approx(route_distance(routes))


def test_same_seed_gives_same_plan():
    customers = random_customers(20)

    first_routes, first_cost = solve(customers)
    second_routes, second_cost = solve(customers)

    assert first_cost == second_cost
    assert [[c.id for c in r] for r in first_routes] == [[c.id for c in r] for r in second_routes]


def test_two_opt_removes_crossing():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    a, b, c, e = (
        Customer(1, 0, 10, 1, 0, 1000, 0),
        Customer(2, 10, 0, 1, 0, 1000, 0),
        Customer(3, 10, 10, 1, 0, 1000, 0),
        Customer(4, 0, 5, 1, 0, 1000, 0),
    )
    crossed = [d, a, b, c, e, d]

    improved = two_opt(crossed, capacity=10)

    assert route_distance([improved]) < route_distance([crossed])
    assert sorted(x.id for x in improved) == sorted(x.id for x in crossed)


def test_two_opt_keeps_time_windows():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    far_first = Customer(1, 10, 0, 1, 0, 11, 0)
    near_later = Customer(2, 1, 0, 1, 15, 1000, 0)
    route = [d, far_first, near_later, d]

    assert two_opt(route, capacity=10) == route


def test_tabu_search_never_returns_worse_or_infeasible_plan():
    customers = random_customers(30, tight_windows=True)
    capacity = CONFIG["vehicle_capacity"]
    routes, _ = solve(customers, iterations=1, n_ants=1)

    improved = TabuSearch(max_iterations=30, tabu_tenure=5).optimize(routes, capacity)

    assert route_distance(improved) <= route_distance(routes) + 1e-9
    assert_valid_solution(improved, customers, capacity)
    assert_valid_solution(routes, customers, capacity)


# ----------------------------
# Start node, travel time
# ----------------------------
def slower(factor):
    return lambda a, b: factor * euclidean_distance(a, b)


def uneven_time(a, b):
    """Not symmetric and without the triangle inequality, as travel times under congestion can be."""
    return euclidean_distance(a, b) * (1 + (int(7 * a.x + 13 * b.y) % 5) / 4)


def test_route_starts_at_the_time_and_load_of_its_start_node():
    start = RouteStart("van", 0, 0, start_time=100, start_load=8)
    stop = Customer(1, 3, 4, 2, 0, 105, 1)
    route = [start, stop, depot()]

    assert route_is_feasible(route, capacity=10)
    assert not route_is_feasible(route, capacity=9)
    assert route_schedule(route) == [(stop, 105.0, 106.0)]

    stop.due = 104
    assert not route_is_feasible(route, capacity=10)


def test_time_windows_follow_travel_time_while_distance_stays_distance():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    stop = Customer(1, 10, 0, 1, 0, 15, 0)
    route = [d, stop, d]

    assert route_is_feasible(route, 10)
    assert not route_is_feasible(route, 10, slower(2))
    assert route_schedule(route, slower(2)) == [(stop, 20.0, 20.0)]

    validate_instance(d, [stop], 10)
    with pytest.raises(InfeasibleInstanceError, match=r"\[1\]"):
        validate_instance(d, [stop], 10, slower(2))


def test_solver_keeps_time_windows_of_the_travel_time_and_reports_distance():
    customers = random_customers(30, tight_windows=True)
    capacity = CONFIG["vehicle_capacity"]
    time_fn = slower(1.5)

    routes, cost = VRPTW_ACO(depot(), customers, CONFIG, euclidean_distance, time_fn).run()

    assert_valid_solution(routes, customers, capacity, time_fn)
    assert cost == pytest.approx(route_distance(routes))

    plan_for_distance_as_time, _ = solve(customers)
    assert not all(route_is_feasible(route, capacity, time_fn) for route in plan_for_distance_as_time)


# ----------------------------
# Objective
# ----------------------------
def with_priorities(customers, share=0.25, seed=5):
    rng = random.Random(seed)

    for c in customers:
        c.priority = rng.randint(2, 5) if rng.random() < share else 1

    return customers


def ant_routes(customers, seed, time_fn=None, capacity=CONFIG["vehicle_capacity"]):
    """Routes as one ant builds them, before any local search."""
    nodes = [depot()] + customers
    pheromones = {a.id: {b.id: 1.0 for b in nodes} for a in nodes}

    return Ant(
        nodes[0], customers, capacity, pheromones, 1.0, 2.0, 2.0, euclidean_distance, random.Random(seed), time_fn
    ).build_solution()


OBJECTIVES = {
    "priorities": lambda: Objective(priority_weight=0.7, vehicle_cost=40),
    "travel time": lambda: Objective(time_fn=uneven_time),
    "priorities and travel time": lambda: Objective(time_fn=uneven_time, priority_weight=0.7, vehicle_cost=40),
}


def test_objective_adds_weighted_arrivals_and_a_cost_per_vehicle_sent_out():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    plain = Customer(1, 3, 0, 1, 0, 1000, 2)
    urgent = Customer(2, 3, 4, 1, 0, 1000, 0, priority=4)
    route = [d, plain, urgent, d]

    # distance 3 + 4 + 5; the urgent stop is reached at 3 + 2 + 4 = 9
    assert Objective().cost([route]) == 12
    assert Objective(priority_weight=0.5, vehicle_cost=7).cost([route]) == 12 + 0.5 * 3 * 9 + 7
    assert Objective(priority_weight=0.5, vehicle_cost=7).cost([route, route]) == 2 * (12 + 13.5 + 7)

    on_the_road = [RouteStart("van", 0, 0, start_time=100, on_the_road=True), plain, urgent, d]
    assert Objective(priority_weight=0.5, vehicle_cost=7).cost([on_the_road]) == 12 + 0.5 * 3 * 109


def test_objective_uses_travel_time_only_for_arrivals():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    urgent = Customer(1, 3, 4, 1, 0, 1000, 0, priority=3)

    assert Objective(time_fn=slower(2)).cost([[d, urgent, d]]) == 10
    assert Objective(time_fn=slower(2), priority_weight=1.0).cost([[d, urgent, d]]) == 10 + 2 * 10


def test_plans_without_urgent_stops_are_compared_by_distance_alone():
    customers = random_customers(5)

    objective = Objective.for_stops(customers, euclidean_distance, None, priority_weight=0.5, vehicle_cost=30)

    assert not objective.exact
    assert objective.cost([[depot(), *customers, depot()]]) == route_distance([[depot(), *customers, depot()]])

    customers[2].priority = 2
    objective = Objective.for_stops(customers, euclidean_distance, None, priority_weight=0.5, vehicle_cost=30)

    assert objective.exact and objective.vehicle_cost == 30


@pytest.mark.parametrize("name", OBJECTIVES)
def test_route_cost_is_the_objective_of_a_feasible_route_and_none_otherwise(name):
    objective = OBJECTIVES[name]()
    capacity = CONFIG["vehicle_capacity"]
    rng = random.Random(3)
    feasible = 0

    for seed in range(60):
        customers = with_priorities(random_customers(4, seed, tight_windows=True), seed=seed)
        rng.shuffle(customers)
        route = [depot(), *customers, depot()]

        if route_is_feasible(route, capacity, objective.time_fn):
            feasible += 1
            assert objective.route_cost(route, capacity) == pytest.approx(objective.cost([route]))
        else:
            assert objective.route_cost(route, capacity) is None

    assert 10 <= feasible <= 50


# ----------------------------
# Local search that re-evaluates
# ----------------------------
def two_opt_by_full_re_evaluation(route, capacity, objective):
    best, best_cost = route, objective.route_cost(route, capacity)
    improved = True

    while improved:
        improved = False

        for i in range(1, len(best) - 2):
            for j in range(i + 1, len(best) - 1):
                candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                cost = objective.route_cost(candidate, capacity)

                if cost is not None and cost < best_cost - EPS:
                    best, best_cost, improved = candidate, cost, True

    return best


def best_move_by_full_re_evaluation(routes, capacity, objective):
    before = objective.cost(routes)
    best = None

    for i, source in enumerate(routes):
        for j in range(1, len(source) - 1):
            for k, target in enumerate(routes):
                for p in range(1, len(target)):
                    if k == i:
                        continue

                    changed = [route[:] for route in routes]
                    changed[k].insert(p, changed[i].pop(j))

                    if all(route_is_feasible(route, capacity, objective.time_fn) for route in changed):
                        delta = objective.cost([route for route in changed if len(route) > 2]) - before

                        if best is None or delta < best[0] - 1e-7:
                            best = (delta, i, j, k, p)

    return best


def test_two_opt_brings_an_urgent_stop_forward_only_when_priorities_count():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    a, b = Customer(1, 5, 0, 1, 0, 1000, 0), Customer(2, 5, 5, 1, 0, 1000, 0)
    urgent = Customer(3, 0, 1, 1, 0, 1000, 0, priority=5)
    route = [d, a, b, urgent, d]

    assert two_opt(route, capacity=10) == route
    assert two_opt(route, capacity=10, objective=Objective(priority_weight=1.0)) == [d, urgent, b, a, d]


def test_two_opt_judges_time_windows_by_travel_time():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    a, b, c, e = (
        Customer(1, 0, 10, 1, 0, 1000, 0),
        Customer(2, 10, 0, 1, 0, 1000, 0),
        Customer(3, 10, 10, 1, 0, 1000, 0),
        Customer(4, 0, 5, 1, 0, 1000, 0),
    )
    crossed = [d, a, b, c, e, d]

    untangled = two_opt(crossed, 10, Objective(time_fn=slower(1)))
    assert route_distance([untangled]) < route_distance([crossed])

    # At a third of the speed the reversed order reaches `a` after it closes.
    a.due = 60
    assert two_opt(crossed, 10, Objective(time_fn=slower(1))) == untangled
    assert two_opt(crossed, 10, Objective(time_fn=slower(3))) != untangled


@pytest.mark.parametrize("name", OBJECTIVES)
@pytest.mark.parametrize("tight_windows", [False, True])
def test_bounded_two_opt_finds_what_full_re_evaluation_finds(name, tight_windows):
    objective = OBJECTIVES[name]()
    changed = 0

    for seed in range(4):
        customers = with_priorities(random_customers(16, seed, tight_windows), seed=seed)

        for route in ant_routes(customers, seed, objective.time_fn, capacity=1000):
            expected = two_opt_by_full_re_evaluation(route, 1000, objective)
            changed += expected != route

            assert two_opt(route, 1000, objective) == expected

    assert changed


def test_two_opt_with_neighbour_lists_stays_feasible_and_never_gets_worse():
    objective = Objective(priority_weight=0.7)
    customers = with_priorities(random_customers(40, 2, tight_windows=True))
    neighbours = nearest_neighbours(customers, euclidean_distance, 5)

    for route in ant_routes(customers, 2, capacity=1000):
        improved = two_opt(route, 1000, objective, neighbours)

        assert sorted(c.id for c in improved) == sorted(c.id for c in route)
        assert objective.route_cost(improved, 1000) <= objective.route_cost(route, 1000)


@pytest.mark.parametrize("name", OBJECTIVES)
def test_tabu_search_picks_the_move_full_re_evaluation_picks(name):
    objective = OBJECTIVES[name]()
    capacity = 30

    for seed in range(4):
        customers = with_priorities(random_customers(14, seed, tight_windows=seed % 2 == 0), seed=seed)
        routes = ant_routes(customers, seed, objective.time_fn, capacity)

        expected = best_move_by_full_re_evaluation(routes, capacity, objective)
        cost = objective.cost(routes)
        move = TabuSearch()._best_exact_move(routes, capacity, objective, {}, 0, cost, cost, None, None, None)

        assert (move is None) == (expected is None)
        if move:
            assert move[1:] == expected[1:]
            assert move[0] == pytest.approx(expected[0])


@pytest.mark.parametrize("name", OBJECTIVES)
def test_re_evaluating_tabu_search_never_returns_worse_or_infeasible_plan(name):
    objective = OBJECTIVES[name]()
    capacity = CONFIG["vehicle_capacity"]
    customers = with_priorities(random_customers(30, tight_windows=True))
    routes = ant_routes(customers, 1, objective.time_fn)
    neighbours = nearest_neighbours(customers, euclidean_distance, 6)

    for lists in (None, neighbours):
        improved = TabuSearch(max_iterations=30, tabu_tenure=5).optimize(routes, capacity, objective, lists, depot())

        assert objective.cost(improved) <= objective.cost(routes) + 1e-9
        assert_valid_solution(improved, customers, capacity, objective.time_fn)


def urgent_stop_at_the_end_of_a_long_route():
    """The chain closes early, so on one route the urgent stop on the other side has to wait for it."""
    d = Customer(0, 0, 0, 0, 0, 10_000, 0)
    chain = [Customer(i, 10 * i, 0, 1, 0, 50, 0) for i in range(1, 5)]
    urgent = Customer(9, -40, 0, 1, 0, 10_000, 0, priority=5)

    return d, [d, *chain, urgent, d]


def test_tabu_search_gives_an_urgent_stop_its_own_vehicle_only_when_that_pays_off():
    d, route = urgent_stop_at_the_end_of_a_long_route()
    tabu = TabuSearch(max_iterations=10, tabu_tenure=3)

    # On its own vehicle the urgent stop is reached at 40 instead of 120, which is worth 4 * 80; the distance stays.
    free = tabu.optimize([route], 10, Objective(priority_weight=1.0), depot=d)
    assert sorted(len(r) for r in free) == [3, 6]

    assert len(tabu.optimize([route], 10, Objective(priority_weight=1.0, vehicle_cost=319), depot=d)) == 2
    assert tabu.optimize([route], 10, Objective(priority_weight=1.0, vehicle_cost=321), depot=d) == [route]
    assert tabu.optimize([route], 10, Objective(priority_weight=1.0), depot=d, max_vehicles=1) == [route]
    assert tabu.optimize([route], 10, Objective(), depot=d) == [route]


def test_empty_vehicle_on_the_road_stays_in_the_plan():
    d = Customer(0, 0, 0, 0, 0, 10_000, 0)
    far_van = RouteStart("far", 100, 0, on_the_road=True)
    near_van = RouteStart("near", 0, 50, on_the_road=True)
    stop = Customer(1, 0, 60, 1, 0, 10_000, 0)

    for objective in (Objective(), Objective(priority_weight=1.0)):
        plan = TabuSearch().optimize([[far_van, stop, d], [near_van, d]], 10, objective)

        assert plan == [[far_van, d], [near_van, stop, d]]


# ----------------------------
# Priorities in the solver
# ----------------------------
def mean_arrival(routes, urgent_only=True):
    arrivals = [
        arrival
        for route in routes
        for customer, arrival, _ in route_schedule(route)
        if customer.priority > 1 or not urgent_only
    ]

    return sum(arrivals) / len(arrivals)


def test_same_seed_gives_same_plan_with_priorities():
    customers = with_priorities(random_customers(25, tight_windows=True))
    options = {"priority_weight": 0.5, "vehicle_cost": 60, "neighbours": 5}

    first_routes, first_cost = solve(customers, **options)
    second_routes, second_cost = solve(customers, **options)

    assert first_cost == second_cost
    assert [[c.id for c in r] for r in first_routes] == [[c.id for c in r] for r in second_routes]


@pytest.mark.parametrize("tight_windows", [False, True])
def test_priorities_bring_urgent_stops_forward_in_a_valid_plan(tight_windows):
    customers = with_priorities(random_customers(30, tight_windows=tight_windows))
    capacity = CONFIG["vehicle_capacity"]

    plain_routes, plain_cost = solve(customers)
    routes, cost = solve(customers, priority_weight=0.5, vehicle_cost=10_000)

    assert_valid_solution(routes, customers, capacity)
    assert cost == pytest.approx(Objective(priority_weight=0.5, vehicle_cost=10_000).cost(routes))
    assert mean_arrival(routes) < 0.8 * mean_arrival(plain_routes)
    assert len(routes) <= len(plain_routes) + 1


def test_weight_zero_or_all_priorities_one_gives_the_plan_without_priorities():
    customers = random_customers(20)
    plain = solve(customers)

    assert solve(customers, priority_weight=0.5, vehicle_cost=60)[1] == plain[1]

    with_priorities(customers)
    assert solve(customers, priority_weight=0.0, vehicle_cost=60)[1] == plain[1]


def test_max_vehicles_limits_the_plan():
    customers = with_priorities(random_customers(30))
    free_routes, _ = solve(customers, priority_weight=0.5, vehicle_cost=0)
    assert len(free_routes) > 4

    routes, _ = solve(customers, priority_weight=0.5, vehicle_cost=0, max_vehicles=4)

    assert len(routes) <= 4
    assert_valid_solution(routes, customers, CONFIG["vehicle_capacity"])


def test_max_vehicles_that_cannot_hold_the_demand_is_rejected_at_once():
    customers = random_customers(30)

    with pytest.raises(InfeasibleInstanceError, match="does not fit into 2 vehicles"):
        solve(customers, max_vehicles=2, iterations=10_000)


def test_max_vehicles_that_the_time_windows_rule_out_ends_with_an_error():
    d = Customer(0, 0, 0, 0, 0, 1000, 0)
    east = Customer(1, 10, 0, 1, 0, 10, 0)
    west = Customer(2, -10, 0, 1, 0, 10, 0)

    with pytest.raises(InfeasibleInstanceError, match="at most 1 vehicles"):
        VRPTW_ACO(d, [east, west], {**CONFIG, "max_vehicles": 1}, euclidean_distance).run()

    routes, _ = VRPTW_ACO(d, [east, west], {**CONFIG, "max_vehicles": 2}, euclidean_distance).run()
    assert len(routes) == 2


# ----------------------------
# Re-planning
# ----------------------------
def van(name, x, y, *stops, at=0.0, load=0):
    return [RouteStart(("van", name), x, y, start_time=at, start_load=load, on_the_road=True, name=name), *stops, depot()]


def test_replan_holds_a_route_up_to_its_last_late_stop_and_plans_behind_it():
    first = Customer(1, 80, 50, 1, 0, 10_000, 0)
    missed = Customer(2, 60, 50, 1, 0, 100, 0)
    after = Customer(3, 70, 50, 1, 0, 10_000, 0)
    new = Customer(4, 55, 50, 1, 0, 10_000, 0)
    route = van("crew", 50, 50, first, missed, after, at=90.0)

    plans, new_plans, unassigned = replan(depot(), [route], [new], 10, Objective(), allow_new_vehicles=False)

    # given: first at 120, missed at 140 (due 100). `new` lies before both, but only the part behind `missed` is open
    assert [[c.id for c in plan[1:-1]] for plan in plans] == [[1, 2, 3, 4]]
    assert plans[0][0] is route[0]
    assert (new_plans, unassigned) == ([], [])
    assert [arrival > c.due for c, arrival, _ in route_schedule(plans[0])] == [False, True, False, False]


@pytest.mark.parametrize("name", [None, *OBJECTIVES])
def test_replan_serves_every_stop_once_within_capacity_and_time_windows(name):
    objective = OBJECTIVES[name]() if name else Objective()
    capacity = 40

    for seed in range(3):
        customers = with_priorities(random_customers(36, seed, tight_windows=True), seed=seed)
        remaining, new = customers[:24], customers[24:]

        # what three vehicles were given by an ant, each already past its first stop
        given = [
            [RouteStart(("van", k), r[1].x, r[1].y, start_time=route_schedule(r, objective.time_fn)[0][2],
                        start_load=r[1].demand, on_the_road=True), *r[2:]]
            for k, r in enumerate(ant_routes(remaining, seed, objective.time_fn, capacity))
        ]

        as_given = [route[:] for route in given]
        options = {"now": 30.0, "tabu": TabuSearch(20, 5), "neighbour_count": 6}

        plans, new_plans, unassigned = replan(depot(), given, new, capacity, objective, **options)

        served = [c.id for plan in plans + new_plans for c in plan[1:-1]]

        assert given == as_given
        assert sorted(served + [c.id for c, _ in unassigned]) == sorted(
            [c.id for route in given for c in route[1:-1]] + [c.id for c in new]
        )
        assert [plan[0] for plan in plans] == [route[0] for route in given]
        assert all(plan[0].start_time == 30.0 and not plan[0].on_the_road for plan in new_plans)

        for plan in plans + new_plans:
            assert route_is_feasible(plan, capacity, objective.time_fn)

        # with nothing new to place, stops only move when that makes the plan cheaper
        rearranged, _, _ = replan(depot(), given, [], capacity, objective, **options)
        assert objective.cost(rearranged) <= objective.cost(given) + 1e-9


def test_replan_reasons_tell_why_no_vehicle_took_a_customer():
    route = van("crew", 60, 50, Customer(1, 70, 50, 6, 0, 10_000, 0), load=2)
    heavy = Customer(2, 65, 50, 20, 0, 10_000, 0)
    closed = Customer(3, 65, 90, 1, 0, 5, 0)
    fits = Customer(4, 65, 50, 2, 0, 10_000, 0)

    plans, new_plans, unassigned = replan(depot(), [route], [heavy, closed, fits], 10, Objective())

    assert [c.id for c in plans[0][1:-1]] == [4, 1]
    assert new_plans == []
    assert [(c.id, reason) for c, reason in unassigned] == [(2, "capacity"), (3, "time_window")]

    _, _, nobody = replan(depot(), [], [fits], 10, Objective(), allow_new_vehicles=False)
    assert [(c.id, reason) for c, reason in nobody] == [(4, "no_vehicle")]


def test_replan_rejects_a_vehicle_that_is_already_over_its_capacity():
    route = van("crew", 60, 50, Customer(1, 70, 50, 6, 0, 10_000, 0), load=5)

    with pytest.raises(InfeasibleInstanceError, match="crew"):
        replan(depot(), [route], [], 10, Objective())


# ----------------------------
# Travel time under congestion
# ----------------------------
def place(node_id, lon, lat):
    return Customer(node_id, lon, lat, 0, 0, float("inf"), 0)


JUNCTION = {"1": {"lat": 51.76, "lon": 19.46}}
WEST, EAST, NORTH = place(1, 19.40, 51.76), place(2, 19.52, 51.76), place(3, 19.40, 51.80)


def congestion(ratio, **settings):
    options = {"k": 1.0, "ratio_free": 0.5, "c_max": 1.5, "radius_km": 0.5, **settings}

    return CongestionTravelTime.from_forecasts(
        haversine_distance, {"1": {"congestion_ratio": ratio}}, JUNCTION, **options
    )


def test_edge_past_a_congested_junction_takes_longer():
    travel_time = congestion(1.1)

    assert travel_time(WEST, EAST) == pytest.approx(haversine_distance(WEST, EAST) * 1.6)
    assert travel_time(EAST, WEST) == travel_time(WEST, EAST)
    assert travel_time.applied


def test_edge_away_from_the_junction_keeps_its_time():
    travel_time = congestion(1.1)

    assert travel_time(WEST, NORTH) == haversine_distance(WEST, NORTH)
    assert not travel_time.applied

    # The junction is 0.5 km from the segment only when the segment is used, not the line through it.
    assert travel_time(place(4, 19.47, 51.76), EAST) == haversine_distance(place(4, 19.47, 51.76), EAST)


@pytest.mark.parametrize("ratio, factor", [(0.3, 1.0), (0.5, 1.0), (1.0, 1.5), (2.0, 2.5), (9.0, 2.5)])
def test_congestion_is_the_ratio_above_free_flow_up_to_a_cap(ratio, factor):
    assert congestion(ratio)(WEST, EAST) == pytest.approx(haversine_distance(WEST, EAST) * factor)


def test_settings_scale_the_slowdown_and_the_reach():
    assert congestion(1.0, k=2.0)(WEST, EAST) == pytest.approx(haversine_distance(WEST, EAST) * 2.0)
    assert congestion(1.0, radius_km=5.0)(WEST, NORTH) > haversine_distance(WEST, NORTH)
    assert congestion(1.0, radius_km=0.01)(WEST, place(5, 19.52, 51.77)) == haversine_distance(WEST, place(5, 19.52, 51.77))


def test_most_congested_junction_in_reach_decides():
    travel_time = CongestionTravelTime.from_forecasts(
        haversine_distance,
        {"1": {"congestion_ratio": 0.7}, 2: {"congestion_ratio": 1.5}, "3": {"congestion_ratio": 9.0}},
        {**JUNCTION, "2": {"lat": 51.7605, "lon": 19.50}, "3": {"lat": 51.90, "lon": 19.46}},
        k=1.0, ratio_free=0.5, c_max=1.5, radius_km=0.5,
    )

    assert travel_time(WEST, EAST) == pytest.approx(haversine_distance(WEST, EAST) * 2.0)


@pytest.mark.parametrize("forecast", [{"congestion_ratio": None}, {"congestion_ratio": float("nan")}, {}])
def test_junction_without_a_usable_forecast_or_a_location_is_ignored(forecast):
    unusable = CongestionTravelTime.from_forecasts(haversine_distance, {"1": forecast}, JUNCTION, 1.0, 0.5, 1.5, 0.5)
    unknown = CongestionTravelTime.from_forecasts(
        haversine_distance, {"7": {"congestion_ratio": 2.0}}, JUNCTION, 1.0, 0.5, 1.5, 0.5
    )

    for travel_time in (unusable, unknown):
        assert travel_time(WEST, EAST) == haversine_distance(WEST, EAST)
        assert not travel_time.applied
