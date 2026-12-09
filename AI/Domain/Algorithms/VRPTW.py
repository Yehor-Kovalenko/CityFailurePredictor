import logging
import math
import random

logger = logging.getLogger(__name__)

EPS = 1e-9
MIN_PHEROMONE = 1e-6
EARTH_RADIUS_KM = 6371.0088
KM_PER_DEGREE = EARTH_RADIUS_KM * math.pi / 180


# ----------------------------
# DOMAIN MODEL
# ----------------------------

class Customer:
    # route[0] is where a vehicle starts: by default at time 0 with nothing on
    # board, as a vehicle that leaves the depot. See RouteStart.
    start_time = 0.0
    start_load = 0
    on_the_road = False

    def __init__(self, cust_id, x, y, demand, ready, due, service, priority=1):
        self.id = cust_id
        self.x = x
        self.y = y
        self.demand = demand
        self.ready = ready
        self.due = due
        self.service = service
        self.priority = priority


class RouteStart(Customer):
    """
    First node of a route whose vehicle does not leave the depot empty at
    time 0: it starts here at `start_time` with `start_load` already used.
    `on_the_road` marks a vehicle that was sent out earlier, so using it is
    not charged as sending out another vehicle. `name` is how the vehicle is
    called in error messages.
    """

    def __init__(self, node_id, x, y, start_time=0.0, start_load=0, on_the_road=False, name=None):
        super().__init__(node_id, x, y, 0, 0, float("inf"), 0)
        self.start_time = start_time
        self.start_load = start_load
        self.on_the_road = on_the_road
        self.name = node_id if name is None else name


class InfeasibleInstanceError(ValueError):
    pass


def euclidean_distance(a, b):
    return math.sqrt((a.x - b.x) ** 2 + (a.y - b.y) ** 2)


def route_distance(routes, distance_fn=euclidean_distance):
    total = 0.0
    for route in routes:
        for i in range(len(route) - 1):
            total += distance_fn(route[i], route[i + 1])
    return total


def route_is_feasible(route, capacity, time_fn=euclidean_distance):
    """route = [start, c1, ..., ck, depot]; checks capacity and time windows."""
    load = route[0].start_load
    current_time = route[0].start_time

    for prev, customer in zip(route, route[1:-1]):
        load += customer.demand
        if load > capacity:
            return False

        arrival = max(current_time + time_fn(prev, customer), customer.ready)
        if arrival > customer.due:
            return False

        current_time = arrival + customer.service

    return True


def route_schedule(route, time_fn=euclidean_distance):
    """Arrival and departure time at every customer of route = [start, c1, ..., ck, depot]."""
    schedule = []
    current_time = route[0].start_time

    for prev, customer in zip(route, route[1:-1]):
        arrival = max(current_time + time_fn(prev, customer), customer.ready)
        current_time = arrival + customer.service

        schedule.append((customer, arrival, current_time))

    return schedule


def haversine_distance(a, b):
    """Great-circle distance in kilometres; x is longitude and y is latitude, in degrees."""
    lon1, lat1, lon2, lat2 = map(math.radians, (a.x, a.y, b.x, b.y))

    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )

    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(h))


def validate_instance(depot, customers, capacity, time_fn=euclidean_distance):
    ids = [c.id for c in customers]

    if len(set(ids)) != len(ids) or depot.id in ids:
        raise InfeasibleInstanceError("Customer ids must be unique and differ from the depot id")

    too_heavy = [c.id for c in customers if c.demand > capacity]
    if too_heavy:
        raise InfeasibleInstanceError(
            f"Demand exceeds vehicle capacity {capacity} for customers {too_heavy}"
        )

    unreachable = [
        c.id for c in customers
        if max(depot.start_time + time_fn(depot, c), c.ready) > c.due
    ]
    if unreachable:
        raise InfeasibleInstanceError(
            f"Time window cannot be met even on a direct trip from the depot for customers {unreachable}"
        )


def precomputed(nodes, distance_fn, time_fn=None):
    """
    (distance, travel time) as lookups by node id, computed once for every
    ordered pair of nodes. When no travel time differs from the distance (no
    time_fn, or nothing that slows an edge down) both are the same function,
    which is what keeps the search on distance deltas.
    """
    def table(fn):
        return {a.id: {b.id: fn(a, b) for b in nodes} for a in nodes}

    def lookup(matrix):
        return lambda a, b: matrix[a.id][b.id]

    distances = table(distance_fn)
    distance = lookup(distances)

    if time_fn is None:
        return distance, distance

    times = table(time_fn)

    return distance, distance if times == distances else lookup(times)


def nearest_neighbours(customers, distance_fn, count):
    """customer id -> ids of its `count` nearest other customers, nearest first (dict keys: ordered and fast to test)."""
    return {
        c.id: dict.fromkeys(
            other.id
            for other in sorted((o for o in customers if o is not c), key=lambda o: distance_fn(c, o))[:count]
        )
        for c in customers
    }


# ----------------------------
# TRAVEL TIME UNDER CONGESTION
# ----------------------------
def segment_distance_km(lon, lat, a, b):
    """Distance from the point (lon, lat) to the segment a-b on a plane laid at the point (equirectangular)."""
    kx = KM_PER_DEGREE * math.cos(math.radians(lat))

    ax, ay = (a.x - lon) * kx, (a.y - lat) * KM_PER_DEGREE
    bx, by = (b.x - lon) * kx, (b.y - lat) * KM_PER_DEGREE
    dx, dy = bx - ax, by - ay

    length_sq = dx * dx + dy * dy
    t = 0.0 if length_sq == 0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / length_sq))

    return math.hypot(ax + t * dx, ay + t * dy)


class CongestionTravelTime:
    """
    Travel time of an edge = distance × (1 + k × congestion), where the
    congestion of an edge is the largest one among the junctions that lie
    within `radius_km` of the straight segment between its ends.

    Needs x = longitude and y = latitude. `applied` turns true once a junction
    was in reach of an edge that was asked for.
    """

    def __init__(self, distance_fn, junctions, k, radius_km):
        self.distance_fn = distance_fn
        self.junctions = list(junctions)
        self.k = k
        self.radius_km = radius_km
        self.applied = False

    @classmethod
    def from_forecasts(cls, distance_fn, forecasts, junction_locations, k, ratio_free, c_max, radius_km):
        """
        forecasts: junction id -> {"congestion_ratio": predicted / congestion threshold, ...}
        junction_locations: junction id -> {"lat": .., "lon": ..}
        A junction counts with congestion = clamp(ratio − ratio_free, 0, c_max);
        one without a location or without a finite ratio is left out.
        """
        junctions = []

        for junction_id, forecast in forecasts.items():
            location = junction_locations.get(str(junction_id))
            ratio = forecast.get("congestion_ratio")

            if location is None or ratio is None or not math.isfinite(ratio):
                continue

            junctions.append((location["lon"], location["lat"], min(c_max, max(0.0, ratio - ratio_free))))

        return cls(distance_fn, junctions, k, radius_km)

    def __call__(self, a, b):
        congestion = 0.0

        for lon, lat, level in self.junctions:
            if segment_distance_km(lon, lat, a, b) <= self.radius_km:
                self.applied = True
                congestion = max(congestion, level)

        return self.distance_fn(a, b) * (1 + self.k * congestion)


# ----------------------------
# OBJECTIVE
# ----------------------------
class Objective:
    """
    The one measure by which plans are compared (ants, best plan, pheromone
    deposit, 2-opt, tabu search, insertion):

        Σ distance + priority_weight · Σ (priority − 1) · arrival + vehicle_cost · vehicles sent out

    A vehicle is sent out by a route that has stops and does not start at a
    vehicle that is already on the road.

    `exact` tells the local searches to score a move by re-evaluating the
    routes it changes. A distance delta is the true change of the objective
    only while the objective is the plain distance and time equals distance.
    """

    def __init__(self, distance_fn=euclidean_distance, time_fn=None, priority_weight=0.0, vehicle_cost=0.0):
        self.distance_fn = distance_fn
        self.time_fn = time_fn or distance_fn
        self.priority_weight = priority_weight
        self.vehicle_cost = vehicle_cost if priority_weight else 0.0
        self.exact = bool(priority_weight) or self.time_fn is not distance_fn

    @classmethod
    def for_stops(cls, stops, distance_fn, time_fn=None, priority_weight=0.0, vehicle_cost=0.0):
        """
        Without a stop of priority above 1 the priority term is zero and the
        vehicle term is dropped with it: it only prices the head start an
        extra vehicle gives to urgent stops, and plans without priorities keep
        being compared by distance alone.
        """
        if priority_weight > 0 and any(stop.priority > 1 for stop in stops):
            return cls(distance_fn, time_fn, priority_weight, vehicle_cost)

        return cls(distance_fn, time_fn)

    def cost(self, routes):
        total = route_distance(routes, self.distance_fn)

        if self.priority_weight:
            for route in routes:
                if len(route) > 2:
                    total += self.priority_weight * sum(
                        (customer.priority - 1) * arrival
                        for customer, arrival, _ in route_schedule(route, self.time_fn)
                    )
                    total += 0.0 if route[0].on_the_road else self.vehicle_cost

        return total

    def route_cost(self, route, capacity):
        """cost([route]) in one pass, or None when the route breaks the capacity or a time window."""
        distance_fn, time_fn, weight = self.distance_fn, self.time_fn, self.priority_weight

        prev = route[0]
        load = prev.start_load
        current_time = prev.start_time
        cost = 0.0

        for customer in route[1:-1]:
            load += customer.demand
            if load > capacity:
                return None

            arrival = max(current_time + time_fn(prev, customer), customer.ready)
            if arrival > customer.due:
                return None

            cost += distance_fn(prev, customer) + weight * (customer.priority - 1) * arrival
            current_time = arrival + customer.service
            prev = customer

        cost += distance_fn(prev, route[-1])

        if weight and len(route) > 2 and not route[0].on_the_road:
            cost += self.vehicle_cost

        return cost


def route_load(route):
    return route[0].start_load + sum(c.demand for c in route[1:-1])


class RouteProfile:
    """
    Times and running cost of a feasible route. They let a local search bound
    from below what a changed route would cost by walking only the changed
    part; a candidate that survives the bound is re-evaluated in full with
    Objective.route_cost before it is accepted.

    The bound holds because the stops behind the change keep their order:
    arriving `d` earlier at the first of them moves every later arrival by at
    most `d`, arriving later never moves one forward. `total` and the bounds
    leave out the vehicle term, which such a change does not touch.
    """

    def __init__(self, route, objective):
        self.route = route
        self.objective = objective

        size = len(route)
        self.arrival = [0.0] * size
        self.departure = [route[0].start_time] * size
        self.cost_so_far = [0.0] * size
        self.weight_from = [0.0] * (size + 1)

        weight = objective.priority_weight

        for p in range(1, size - 1):
            prev, customer = route[p - 1], route[p]

            self.arrival[p] = max(self.departure[p - 1] + objective.time_fn(prev, customer), customer.ready)
            self.departure[p] = self.arrival[p] + customer.service
            self.cost_so_far[p] = (
                self.cost_so_far[p - 1]
                + objective.distance_fn(prev, customer)
                + weight * (customer.priority - 1) * self.arrival[p]
            )

        for p in range(size - 2, 0, -1):
            self.weight_from[p] = self.weight_from[p + 1] + weight * (route[p].priority - 1)

        self.total = self.cost_so_far[size - 2] + objective.distance_fn(route[-2], route[-1])

    def _visit(self, cost, departure, prev, customer):
        """Cost and departure after going on from prev to customer; None when that misses the time window."""
        arrival = max(departure + self.objective.time_fn(prev, customer), customer.ready)

        if arrival > customer.due:
            return None

        cost += (
            self.objective.distance_fn(prev, customer)
            + self.objective.priority_weight * (customer.priority - 1) * arrival
        )

        return cost, arrival + customer.service

    def _bound_with_tail(self, cost, departure, last, tail):
        """Lower bound of the total when `last` (left at `departure`, `cost` so far) is followed by positions tail.. of the route."""
        route, objective = self.route, self.objective
        first = route[tail]
        cost += objective.distance_fn(last, first)

        if tail == len(route) - 1:
            return cost

        earlier = self.arrival[tail] - max(departure + objective.time_fn(last, first), first.ready)

        cost += self.total - self.cost_so_far[tail - 1] - objective.distance_fn(route[tail - 1], first)

        return cost - max(0.0, earlier) * self.weight_from[tail]

    def insertion_bound(self, customer, p):
        """Lower bound of the total with customer inserted at position p; None when it would arrive too late."""
        visited = self._visit(self.cost_so_far[p - 1], self.departure[p - 1], self.route[p - 1], customer)

        if visited is None:
            return None

        return self._bound_with_tail(*visited, customer, p)

    def reversal_bound(self, i, j):
        """Lower bound of the total with positions i..j reversed; None when a reversed stop is reached too late."""
        route = self.route
        state = self.cost_so_far[i - 1], self.departure[i - 1]
        prev = route[i - 1]

        for p in range(j, i - 1, -1):
            state = self._visit(*state, prev, route[p])

            if state is None:
                return None

            prev = route[p]

        return self._bound_with_tail(*state, prev, j + 1)


def insertion_delta(customer, route, p, profile, cost, capacity, objective, limit):
    """
    Change of the objective when customer is put at position p of route (a
    feasible route with the given profile and cost). None when that is
    infeasible or not below `limit`.
    """
    bound = profile.insertion_bound(customer, p)

    if bound is None or bound - profile.total >= limit:
        return None

    changed = objective.route_cost(route[:p] + [customer] + route[p:], capacity)

    if changed is None or changed - cost >= limit:
        return None

    return changed - cost


# ----------------------------
# 2-OPT
# ----------------------------
def two_opt(route, capacity, objective=None, neighbours=None):
    """
    Reverses segments of a single route while that lowers the objective and
    stays feasible. With an exact objective and neighbour lists, a reversal is
    only tried when one of the two edges it creates joins a customer with one
    of its nearest neighbours or with an end of the route.
    """
    objective = objective or Objective()

    if objective.exact:
        return _two_opt_exact(route, capacity, objective, neighbours)

    distance_fn = objective.distance_fn
    best = route
    improved = True

    while improved:
        improved = False

        for i in range(1, len(best) - 2):
            for j in range(i + 1, len(best) - 1):
                delta = (
                    distance_fn(best[i - 1], best[j]) + distance_fn(best[i], best[j + 1])
                    - distance_fn(best[i - 1], best[i]) - distance_fn(best[j], best[j + 1])
                )

                if delta >= -EPS:
                    continue

                candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]

                if route_is_feasible(candidate, capacity, objective.time_fn):
                    best = candidate
                    improved = True

    return best


def _two_opt_exact(route, capacity, objective, neighbours):
    best = route
    best_cost = objective.route_cost(route, capacity)

    if best_cost is None:
        return route

    profile = RouteProfile(best, objective)
    last = len(route) - 2
    improved = True

    # Ends: every accepted route is strictly cheaper than the one before.
    while improved:
        improved = False

        for i in range(1, last):
            for j in range(i + 1, last + 1):
                if neighbours is not None and not (
                    i == 1 or j == last
                    or best[j].id in neighbours[best[i - 1].id]
                    or best[j + 1].id in neighbours[best[i].id]
                ):
                    continue

                bound = profile.reversal_bound(i, j)

                if bound is None or bound >= profile.total - EPS:
                    continue

                candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                cost = objective.route_cost(candidate, capacity)

                if cost is not None and cost < best_cost - EPS:
                    best = candidate
                    best_cost = cost
                    profile = RouteProfile(best, objective)
                    improved = True

    return best


# ----------------------------
# TABU SEARCH
# ----------------------------
class TabuSearch:
    """Relocate neighbourhood: move one customer to another route.

    The best admissible move is applied even when it makes the solution worse,
    and the moved customer is tabu for `tabu_tenure` iterations unless the move
    beats the best solution found so far.

    With priorities in the objective a move may also put the customer on a new
    route from `depot`, as long as the plan stays within `max_vehicles`; the
    vehicle term of the objective is what such a move has to pay for.
    """

    def __init__(self, max_iterations=50, tabu_tenure=10):
        self.max_iterations = max_iterations
        self.tabu_tenure = tabu_tenure

    def optimize(self, routes, capacity, objective=None, neighbours=None, depot=None, max_vehicles=None):
        objective = objective or Objective()

        current = [route[:] for route in routes]
        current_cost = objective.cost(current)

        best = [route[:] for route in current]
        best_cost = current_cost

        tabu_until = {}
        no_improve = 0

        for iteration in range(self.max_iterations):
            if objective.exact:
                move = self._best_exact_move(
                    current, capacity, objective, tabu_until, iteration, current_cost, best_cost,
                    neighbours, depot, max_vehicles,
                )
            else:
                move = self._best_move(
                    current, capacity, objective, tabu_until, iteration, current_cost, best_cost
                )

            if move is None:
                break

            delta, i, j, k, p = move

            customer = current[i].pop(j)

            if k == len(current):
                current.append([depot, customer, depot])
            else:
                current[k].insert(p, customer)

            # A vehicle on the road stays in the plan even with nothing left to do.
            current = [route for route in current if len(route) > 2 or route[0].on_the_road]
            current_cost += delta

            tabu_until[customer.id] = iteration + self.tabu_tenure

            if current_cost < best_cost - EPS:
                best = [route[:] for route in current]
                best_cost = current_cost
                no_improve = 0
            else:
                no_improve += 1

            if no_improve > self.tabu_tenure:
                break

        return best

    def _best_move(self, routes, capacity, objective, tabu_until, iteration, current_cost, best_cost):
        distance_fn = objective.distance_fn
        loads = [route_load(route) for route in routes]
        candidates = []

        for i, source in enumerate(routes):
            for j in range(1, len(source) - 1):
                customer = source[j]
                removal_gain = (
                    distance_fn(source[j - 1], customer) + distance_fn(customer, source[j + 1])
                    - distance_fn(source[j - 1], source[j + 1])
                )

                for k, target in enumerate(routes):
                    if k == i or loads[k] + customer.demand > capacity:
                        continue

                    for p in range(1, len(target)):
                        insertion_cost = (
                            distance_fn(target[p - 1], customer) + distance_fn(customer, target[p])
                            - distance_fn(target[p - 1], target[p])
                        )
                        candidates.append((insertion_cost - removal_gain, i, j, k, p))

        candidates.sort(key=lambda move: move[0])

        for delta, i, j, k, p in candidates:
            customer = routes[i][j]

            is_tabu = tabu_until.get(customer.id, -1) > iteration
            if is_tabu and current_cost + delta >= best_cost - EPS:
                continue

            new_target = routes[k][:p] + [customer] + routes[k][p:]
            new_source = routes[i][:j] + routes[i][j + 1:]

            if (
                route_is_feasible(new_target, capacity, objective.time_fn)
                and route_is_feasible(new_source, capacity, objective.time_fn)
            ):
                return delta, i, j, k, p

        return None

    def _best_exact_move(
        self, routes, capacity, objective, tabu_until, iteration, current_cost, best_cost,
        neighbours, depot, max_vehicles,
    ):
        costs = [objective.route_cost(route, capacity) for route in routes]
        loads = [route_load(route) for route in routes]
        profiles = [RouteProfile(route, objective) for route in routes]
        targets = _insertion_targets(routes, neighbours)

        # Only the priority term can make an extra vehicle worth its distance.
        may_open_route = (
            depot is not None
            and objective.priority_weight > 0
            and (max_vehicles is None or len(routes) < max_vehicles)
        )

        # A tabu customer may only move when that beats the best plan found so far.
        aspiration = best_cost - EPS - current_cost

        best = None
        best_delta = float("inf")

        for i, source in enumerate(routes):
            for j in range(1, len(source) - 1):
                customer = source[j]

                source_cost = objective.route_cost(source[:j] + source[j + 1:], capacity)
                if source_cost is None:
                    continue

                removal = source_cost - costs[i]
                is_tabu = tabu_until.get(customer.id, -1) > iteration

                for k, p in targets(customer):
                    if k == i or loads[k] + customer.demand > capacity:
                        continue

                    limit = min(best_delta, aspiration) if is_tabu else best_delta
                    insertion = insertion_delta(
                        customer, routes[k], p, profiles[k], costs[k], capacity, objective, limit - removal
                    )

                    if insertion is not None:
                        best_delta = removal + insertion
                        best = (best_delta, i, j, k, p)

                # Alone on its route the customer would only swap one vehicle for another.
                if may_open_route and len(source) > 3:
                    limit = min(best_delta, aspiration) if is_tabu else best_delta
                    route_cost = objective.route_cost([depot, customer, depot], capacity)

                    if route_cost is not None and removal + route_cost < limit:
                        best_delta = removal + route_cost
                        best = (best_delta, i, j, len(routes), 1)

        return best


def _insertion_targets(routes, neighbours):
    """
    customer -> (route index, position) pairs where it may be inserted: every
    position, or with neighbour lists only the ends of each route and the
    places next to one of the customer's nearest neighbours.
    """
    if neighbours is None:
        everywhere = [(k, p) for k, route in enumerate(routes) for p in range(1, len(route))]

        return lambda customer: everywhere

    place = {node.id: (k, p) for k, route in enumerate(routes) for p, node in enumerate(route) if 0 < p < len(route) - 1}
    ends = [(k, p) for k, route in enumerate(routes) for p in sorted({1, len(route) - 1})]

    def near(customer):
        positions = dict.fromkeys(ends)

        for neighbour_id in neighbours[customer.id]:
            if neighbour_id in place:
                k, p = place[neighbour_id]
                positions[(k, p)] = None
                positions[(k, p + 1)] = None

        return list(positions)

    return near


# ----------------------------
# ANT
# ----------------------------
class Ant:
    def __init__(
        self, depot, customers, capacity, pheromones, alpha, beta, urgency_coef,
        distance_fn=euclidean_distance, rng=random, time_fn=None,
    ):
        self.depot = depot
        self.customers = customers
        self.capacity = capacity
        self.pheromones = pheromones
        self.alpha = alpha
        self.beta = beta
        self.urgency_coef = urgency_coef
        self.distance_fn = distance_fn
        self.time_fn = time_fn or distance_fn
        self.rng = rng

        self.routes = []
        self.cost = float("inf")

    def build_solution(self):
        unvisited = self.customers[:]
        routes = []

        while unvisited:
            route = [self.depot]
            load = self.depot.start_load
            current_time = self.depot.start_time

            while True:
                last = route[-1]

                feasible = []
                for c in unvisited:
                    if load + c.demand > self.capacity:
                        continue

                    arrival = max(current_time + self.time_fn(last, c), c.ready)

                    if arrival > c.due:
                        continue

                    feasible.append(c)

                if not feasible:
                    break

                next_customer = self._select_next(last, feasible, current_time)

                travel_time = self.time_fn(last, next_customer)

                current_time = max(current_time + travel_time, next_customer.ready)
                current_time += next_customer.service
                load += next_customer.demand

                route.append(next_customer)
                unvisited.remove(next_customer)

            if len(route) == 1:
                raise InfeasibleInstanceError(
                    f"Customers {[c.id for c in unvisited]} cannot be served by an empty vehicle"
                )

            route.append(self.depot)
            routes.append(route)

        self.routes = routes
        return routes

    def _select_next(self, last, feasible, current_time):
        scores = []
        total = 0

        for c in feasible:
            pher = self.pheromones[last.id][c.id] ** self.alpha
            heuristic = 1 / (self.distance_fn(last, c) + 1)
            urgency = 1 / (max(1, c.due - current_time) + 1)

            score = pher * ((heuristic + self.urgency_coef * urgency) ** self.beta)

            scores.append((c, score))
            total += score

        if total == 0:
            return self.rng.choice(feasible)

        r = self.rng.random()
        acc = 0

        for c, s in scores:
            acc += s / total
            if r <= acc:
                return c

        return scores[-1][0]


# ----------------------------
# ACO CORE
# ----------------------------
class VRPTW_ACO:
    """
    config may carry, next to the optimizer settings: priority_weight and
    vehicle_cost (see Objective), max_vehicles and neighbours (size of the
    neighbour lists of the tabu search when moves are re-evaluated).
    """

    def __init__(self, depot, customers, config, distance_fn, time_fn=None):
        self.depot = depot
        self.customers = customers

        self.capacity = config["vehicle_capacity"]
        self.n_ants = config["n_ants"]
        self.iterations = config["iterations"]
        self.evaporation = config["evaporation"]
        self.alpha = config["alpha"]
        self.beta = config["beta"]
        self.urgency_coef = config["coef_urgency"]
        self.stagnation_limit = config.get("stagnation_limit", 10)
        self.max_vehicles = config.get("max_vehicles")
        self.rng = random.Random(config.get("seed"))

        self.tabu = TabuSearch(
            config["tabu_max_iterations"],
            config["tabu_tenure"]
        )

        validate_instance(depot, customers, self.capacity, time_fn or distance_fn)
        self._validate_fleet()

        nodes = [depot] + customers

        self.distance_fn, self.time_fn = precomputed(nodes, distance_fn, time_fn)

        self.objective = Objective.for_stops(
            customers, self.distance_fn, self.time_fn,
            config.get("priority_weight", 0.0), config.get("vehicle_cost", 0.0),
        )

        self.neighbours = None
        if self.objective.exact and config.get("neighbours"):
            self.neighbours = nearest_neighbours(customers, self.distance_fn, config["neighbours"])

        self.pheromones = {
            i.id: {j.id: 1.0 for j in nodes}
            for i in nodes
        }

    def run(self):
        if not self.customers:
            return [], 0.0

        best_routes = None
        best_cost = float("inf")
        stagnation = 0

        for it in range(self.iterations):
            ants = self._spawn_ants()
            improved = False

            self._build_plans(ants)

            for ant in ants:
                if ant.cost < best_cost - EPS:
                    best_cost = ant.cost
                    best_routes = ant.routes
                    improved = True

            self._evaporate()
            self._deposit(ants)

            stagnation = 0 if improved else stagnation + 1

            if stagnation > self.stagnation_limit and best_routes is not None:
                logger.info("Tabu search triggered")

                best_routes = self.tabu.optimize(
                    best_routes, self.capacity, self.objective, self.neighbours, self.depot, self.max_vehicles
                )
                best_cost = self.objective.cost(best_routes)
                stagnation = 0

            logger.debug("Iter %s | best=%.2f", it, best_cost)

        if best_routes is None:
            raise InfeasibleInstanceError(f"No plan with at most {self.max_vehicles} vehicles was found")

        if self.objective.exact:
            return self._polish(best_routes, best_cost)

        return best_routes, best_cost

    def _polish(self, routes, cost):
        """
        Tabu search runs on stagnation only, so the best plan may never have
        met it. Where urgent stops can be worth a vehicle of their own that
        would leave the answer to chance: the plan gets one last pass.
        """
        polished = self.tabu.optimize(
            routes, self.capacity, self.objective, self.neighbours, self.depot, self.max_vehicles
        )
        polished = [two_opt(route, self.capacity, self.objective, self.neighbours) for route in polished]
        polished_cost = self.objective.cost(polished)

        if polished_cost < cost - EPS:
            return polished, polished_cost

        return routes, cost

    def _validate_fleet(self):
        if self.max_vehicles is None:
            return

        demand = sum(c.demand for c in self.customers)

        if demand > self.max_vehicles * self.capacity:
            raise InfeasibleInstanceError(
                f"Total demand {demand} does not fit into {self.max_vehicles} vehicles of capacity {self.capacity}"
            )

    def _build_plans(self, ants):
        """Leaves every ant with its routes and their cost; a plan above max_vehicles costs infinity."""
        for ant in ants:
            routes = ant.build_solution()

            if self.max_vehicles is not None and len(routes) > self.max_vehicles:
                ant.routes, ant.cost = routes, float("inf")
                continue

            if not self.objective.exact:
                routes = [two_opt(route, self.capacity, self.objective) for route in routes]

            ant.routes = routes
            ant.cost = self.objective.cost(routes)

        if self.objective.exact:
            # Scoring a 2-opt move by re-evaluation is too slow to do for each
            # ant: only the best plan of the iteration is polished.
            best = min(ants, key=lambda ant: ant.cost)

            if best.cost < float("inf"):
                best.routes = [
                    two_opt(route, self.capacity, self.objective, self.neighbours) for route in best.routes
                ]
                best.cost = self.objective.cost(best.routes)

    def _spawn_ants(self):
        return [
            Ant(
                self.depot,
                self.customers,
                self.capacity,
                self.pheromones,
                self.alpha,
                self.beta,
                self.urgency_coef,
                self.distance_fn,
                self.rng,
                self.time_fn,
            )
            for _ in range(self.n_ants)
        ]

    def _evaporate(self):
        for i in self.pheromones:
            for j in self.pheromones[i]:
                self.pheromones[i][j] = max(
                    self.pheromones[i][j] * (1 - self.evaporation),
                    MIN_PHEROMONE,
                )

    def _deposit(self, ants):
        for ant in ants:
            if ant.cost <= 0 or ant.cost == float("inf"):
                continue

            deposit = 1 / ant.cost

            for route in ant.routes:
                for i in range(len(route) - 1):
                    a = route[i].id
                    b = route[i + 1].id

                    self.pheromones[a][b] += deposit


# ----------------------------
# RE-PLANNING
# ----------------------------
NO_VEHICLE = "no_vehicle"
CAPACITY = "capacity"
TIME_WINDOW = "time_window"


def replan(
    depot, vehicle_routes, new_customers, capacity, objective,
    now=0.0, allow_new_vehicles=True, tabu=None, neighbour_count=None,
):
    """
    Fits new customers into a plan that is already being driven.

    vehicle_routes: [start, *remaining stops, depot] per vehicle, where start
    is a RouteStart at the vehicle's position with the time it is free from
    and the capacity it has used.

    A remaining stop that the given order already reaches too late stays where
    it is, and so does everything before it on that route: the vehicle is
    planned from its last late stop on. Everything behind that is open. New
    customers go in one at a time, always the customer and the place that
    raise the objective least, into a route or (when allowed) into a new
    vehicle that leaves the depot at `now`. 2-opt and relocation then go over
    the open stops; a stop only moves when that lowers the objective.

    Returns (routes of the vehicles in the given order, routes of the new
    vehicles, [(customer, reason)] for new customers that fit nowhere).
    """
    tabu = tabu or TabuSearch()
    pending = list(new_customers)

    _validate_replan(depot, vehicle_routes, pending, capacity)

    held_stops = []
    routes = []

    for route in vehicle_routes:
        held, open_route = _resume_after_late_stops(route, objective.time_fn)
        held_stops.append(held)
        routes.append(open_route)

    resumed = [route[0] for route in routes]
    new_start = RouteStart(("new vehicle",), depot.x, depot.y, start_time=now)
    open_stops = [c for route in routes for c in route[1:-1]] + pending

    distance_fn, time_fn = precomputed(
        [depot, new_start, *resumed, *open_stops], objective.distance_fn,
        None if objective.time_fn is objective.distance_fn else objective.time_fn,
    )
    search = Objective(distance_fn, time_fn, objective.priority_weight, objective.vehicle_cost)

    neighbours = None
    if search.exact and neighbour_count:
        neighbours = nearest_neighbours(open_stops, distance_fn, neighbour_count)

    spare_vehicle = [new_start, depot] if allow_new_vehicles else None

    while True:
        inserted = _insert_cheapest(pending, routes, capacity, search, spare_vehicle)

        routes = [two_opt(route, capacity, search, neighbours) for route in routes]
        routes = tabu.optimize(routes, capacity, search, neighbours)
        routes = [two_opt(route, capacity, search, neighbours) for route in routes]

        # Another round only when the last one placed somebody: the moves may have made room.
        if not inserted or not pending:
            break

    by_start = {id(route[0]): route for route in routes}

    vehicle_plans = [
        [given[0], *held, *by_start[id(start)][1:]]
        for given, held, start in zip(vehicle_routes, held_stops, resumed)
    ]
    new_plans = [route for route in routes if route[0] is new_start]

    spare = [capacity - route_load(route) for route in routes] + ([capacity] if allow_new_vehicles else [])
    unassigned = [(customer, _unassigned_reason(customer, spare)) for customer in pending]

    return vehicle_plans, new_plans, unassigned


def _validate_replan(depot, vehicle_routes, new_customers, capacity):
    stops = [c for route in vehicle_routes for c in route[1:-1]] + new_customers
    ids = [depot.id] + [route[0].id for route in vehicle_routes] + [c.id for c in stops]

    if len(set(ids)) != len(ids):
        raise InfeasibleInstanceError("Stop ids must be unique and differ from the depot id")

    overloaded = [route[0].name for route in vehicle_routes if route_load(route) > capacity]
    if overloaded:
        raise InfeasibleInstanceError(
            f"Load and remaining stops exceed vehicle capacity {capacity} for vehicles {overloaded}"
        )


def _resume_after_late_stops(route, time_fn):
    """
    (stops that stay as they are, route that is still open to planning).

    Without a late stop the route is open as it is. Otherwise it is held up to
    its last late stop, and the open part starts there when that stop is done.
    """
    schedule = route_schedule(route, time_fn)
    late = [p for p, (customer, arrival, _) in enumerate(schedule, start=1) if arrival > customer.due]

    if not late:
        return [], route[:]

    last = late[-1]
    held = route[1:last + 1]

    start = RouteStart(
        ("resume", route[0].id), held[-1].x, held[-1].y,
        start_time=schedule[last - 1][2],
        start_load=route_load(route[:last + 1] + route[-1:]),
        on_the_road=True,
    )

    return held, [start, *route[last + 1:]]


def _insert_cheapest(pending, routes, capacity, objective, spare_vehicle):
    """
    Moves customers from pending into routes for as long as one fits, each
    time the customer and the place that raise the objective least; a copy of
    spare_vehicle becomes a new route when that is the cheapest place.
    Returns how many customers found a place.
    """
    inserted = 0

    while pending:
        candidates = routes + ([spare_vehicle] if spare_vehicle else [])
        profiles = [RouteProfile(route, objective) for route in candidates]
        costs = [objective.route_cost(route, capacity) for route in candidates]
        loads = [route_load(route) for route in candidates]

        best = None
        best_delta = float("inf")

        for customer in pending:
            for k, route in enumerate(candidates):
                if loads[k] + customer.demand > capacity:
                    continue

                for p in range(1, len(route)):
                    delta = insertion_delta(customer, route, p, profiles[k], costs[k], capacity, objective, best_delta)

                    if delta is not None:
                        best_delta = delta
                        best = (customer, k, p)

        if best is None:
            break

        customer, k, p = best

        if k == len(routes):
            routes.append(spare_vehicle[:])

        routes[k].insert(p, customer)
        pending.remove(customer)
        inserted += 1

    return inserted


def _unassigned_reason(customer, spare_capacities):
    """Why none of the vehicles that were tried (a new one included, when allowed) took the customer."""
    if not spare_capacities:
        return NO_VEHICLE

    if all(customer.demand > spare for spare in spare_capacities):
        return CAPACITY

    return TIME_WINDOW
