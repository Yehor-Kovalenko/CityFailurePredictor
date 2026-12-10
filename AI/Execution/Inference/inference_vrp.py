import logging

from AI.Domain.Algorithms.VRPTW import (
    CongestionTravelTime,
    InfeasibleInstanceError,
    Objective,
    TabuSearch,
    VRPTW_ACO,
    euclidean_distance,
    replan,
)

logger = logging.getLogger(__name__)

OVERRIDABLE_OPTIONS = ("vehicle_capacity", "seed", "max_vehicles")

# Defaults of the optional sections of the vrp config (see the README, "Route Optimization").
OBJECTIVE_DEFAULTS = {"priority_weight": 0.5, "vehicle_cost_round_trips": 4.0}
TRAFFIC_DEFAULTS = {"k": 1.0, "ratio_free": 0.5, "c_max": 1.5, "radius_km": 0.5}
LOCAL_SEARCH_DEFAULTS = {"neighbours": 10}


class InferenceRoutesService:
    def __init__(self, config):
        self.config = config

        optimizer = config["optimizer"]
        raw = config.get("raw", {})

        self.max_customers = config.get("limits", {}).get("max_customers")
        self.objective = {**OBJECTIVE_DEFAULTS, **raw.get("objective", {})}
        self.traffic = {**TRAFFIC_DEFAULTS, **raw.get("traffic", {})}
        self.local_search = {**LOCAL_SEARCH_DEFAULTS, **raw.get("local_search", {})}

        logger.info(
            "Routes service initialized | ants=%s iterations=%s capacity=%s",
            optimizer["n_ants"],
            optimizer["iterations"],
            optimizer["vehicle_capacity"],
        )

    def handle_request(self, request):
        """
        request.data: depot and
        - customers, to plan from scratch, or mode "replan" with vehicles
          ([start, *remaining stops] each), new_customers, now and
          allow_new_vehicles,
        - options: per-request values for vehicle_capacity, seed and max_vehicles,
        - distance_fn: distance between two points (default: euclidean),
        - traffic: {"forecasts", "junction_locations"} to slow travel down
          near congested junctions (default: travel time = distance).

        The result names the functions the plan was made with, so that the
        caller describes it with the same distances and travel times.
        """
        data = request.data
        distance_fn = data.get("distance_fn") or euclidean_distance
        time_fn = self._travel_time(distance_fn, data.get("traffic"))

        optimizer = dict(self.config["optimizer"])

        for key, value in (data.get("options") or {}).items():
            if key in OVERRIDABLE_OPTIONS and value is not None:
                optimizer[key] = value

        if data.get("mode") == "replan":
            result = self._replan(data, optimizer, distance_fn, time_fn)
        else:
            result = self._optimize(data, optimizer, distance_fn, time_fn)

        logger.info("VRP completed | cost=%.2f routes=%s", result["cost"], len(result["routes"]))

        return {
            **result,
            "distance_fn": distance_fn,
            "time_fn": time_fn or distance_fn,
            "traffic_applied": bool(time_fn and time_fn.applied),
        }

    def _optimize(self, data, optimizer, distance_fn, time_fn):
        depot = data["depot"]
        customers = data["customers"]

        self._check_size(len(customers))

        logger.info("Running VRP | customers=%s depot=(%s,%s)", len(customers), depot.x, depot.y)

        solver = VRPTW_ACO(
            depot=depot,
            customers=customers,
            config={
                **optimizer,
                "priority_weight": self.objective["priority_weight"],
                "vehicle_cost": self._vehicle_cost(depot, customers, distance_fn),
                "neighbours": self.local_search["neighbours"],
            },
            distance_fn=distance_fn,
            time_fn=time_fn,
        )

        routes, cost = solver.run()

        return {"routes": routes, "cost": cost}

    def _replan(self, data, optimizer, distance_fn, time_fn):
        depot = data["depot"]
        vehicle_routes = [[*vehicle, depot] for vehicle in data["vehicles"]]
        new_customers = data["new_customers"]
        stops = [stop for route in vehicle_routes for stop in route[1:-1]] + new_customers

        # Vehicles are nodes of the problem too: every one adds a row to the distance table.
        self._check_size(len(stops) + len(vehicle_routes))

        logger.info(
            "Re-planning | vehicles=%s remaining=%s new=%s",
            len(vehicle_routes), len(stops) - len(new_customers), len(new_customers),
        )

        objective = Objective.for_stops(
            stops, distance_fn, time_fn,
            self.objective["priority_weight"], self._vehicle_cost(depot, stops, distance_fn),
        )

        vehicle_plans, new_plans, unassigned = replan(
            depot, vehicle_routes, new_customers, optimizer["vehicle_capacity"], objective,
            now=data["now"],
            allow_new_vehicles=data["allow_new_vehicles"],
            tabu=TabuSearch(optimizer["tabu_max_iterations"], optimizer["tabu_tenure"]),
            neighbour_count=self.local_search["neighbours"],
        )

        routes = vehicle_plans + new_plans

        return {
            "routes": routes,
            "cost": objective.cost(routes),
            "known_vehicles": len(vehicle_plans),
            "unassigned": unassigned,
        }

    def _check_size(self, stops):
        if self.max_customers is not None and stops > self.max_customers:
            raise InfeasibleInstanceError(f"Too many customers: {stops} (limit {self.max_customers})")

    def _travel_time(self, distance_fn, traffic):
        """None without traffic data: travel time is the distance then."""
        if traffic is None:
            return None

        return CongestionTravelTime.from_forecasts(
            distance_fn, traffic["forecasts"], traffic["junction_locations"], **self.traffic
        )

    def _vehicle_cost(self, depot, stops, distance_fn):
        """
        What sending out one more vehicle adds to the objective: a number of
        average round trips between the depot and a stop of this request, so
        that it means the same in kilometres and in any coordinate unit.
        """
        if not stops:
            return 0.0

        mean_round_trip = 2 * sum(distance_fn(depot, stop) for stop in stops) / len(stops)

        return self.objective["vehicle_cost_round_trips"] * mean_round_trip
