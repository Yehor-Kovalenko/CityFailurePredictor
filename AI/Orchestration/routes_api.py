from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from AI.Domain.Algorithms.VRPTW import (
    Customer,
    RouteStart,
    euclidean_distance,
    haversine_distance,
    route_distance,
    route_load,
    route_schedule,
)
from AI.Orchestration.request_manager import Request

DEPOT_ID = "__depot__"

DISTANCES = {
    "euclidean": euclidean_distance,
    "haversine": haversine_distance,
}


MAX_VEHICLES = 500
MAX_STOPS = 1000


class RequestModel(BaseModel):
    """Infinite and NaN numbers would turn into plans that cannot be compared or serialised."""

    model_config = ConfigDict(allow_inf_nan=False)


class Location(RequestModel):
    x: float
    y: float


class RouteCustomer(RequestModel):
    id: str = Field(min_length=1)
    x: float
    y: float
    demand: float = Field(default=0, ge=0)
    readyTime: float = Field(default=0, ge=0)
    dueTime: float | None = Field(default=None, ge=0)
    serviceTime: float = Field(default=0, ge=0)
    priority: int = Field(default=1, ge=1, le=5)


class RoutePlanningRequest(RequestModel):
    """
    Without traffic the travel time between two points equals their distance,
    so time windows and service times use the unit of the chosen metric: the
    coordinate unit for "euclidean", kilometres for "haversine" (x = longitude,
    y = latitude). useTraffic stretches the travel time of edges that pass a
    junction with a congestion forecast.
    """

    depot: Location
    vehicleCapacity: float | None = Field(default=None, gt=0)
    metric: Literal["euclidean", "haversine"] = "euclidean"
    useTraffic: bool = False

    @model_validator(mode="after")
    def traffic_needs_geographic_coordinates(self):
        if self.useTraffic and self.metric != "haversine":
            raise ValueError(
                'useTraffic needs metric "haversine" (x = longitude, y = latitude): '
                "junctions are placed by their geographic coordinates"
            )

        return self


class RouteOptimizationRequest(RoutePlanningRequest):
    customers: list[RouteCustomer] = Field(min_length=1, max_length=MAX_STOPS)
    maxVehicles: int | None = Field(default=None, ge=1)
    seed: int | None = None


class VehicleState(RequestModel):
    vehicleId: str = Field(min_length=1)
    position: Location
    availableAt: float = Field(ge=0)
    load: float = Field(default=0, ge=0)
    remainingStops: list[RouteCustomer] = Field(default=[], max_length=MAX_STOPS)


class RouteReplanRequest(RoutePlanningRequest):
    """
    Stops that were already served are not sent. A vehicle goes on from
    `position` at `availableAt` with `load` of its capacity used; a new
    vehicle leaves the depot at `now`.
    """

    now: float = Field(ge=0)
    allowNewVehicles: bool = True
    vehicles: list[VehicleState] = Field(default=[], max_length=MAX_VEHICLES)
    newCustomers: list[RouteCustomer] = Field(default=[], max_length=MAX_STOPS)

    @model_validator(mode="after")
    def vehicles_are_distinct_and_not_free_before_now(self):
        ids = [vehicle.vehicleId for vehicle in self.vehicles]

        if len(set(ids)) != len(ids):
            raise ValueError("vehicleId must be unique")

        early = [vehicle.vehicleId for vehicle in self.vehicles if vehicle.availableAt < self.now]
        if early:
            raise ValueError(f"availableAt must not be before now for vehicles {early}")

        return self


class RouteStop(BaseModel):
    customerId: str
    arrivalTime: float
    departureTime: float
    priority: int = 1
    late: bool = False


class VehicleRoute(BaseModel):
    vehicle: int
    vehicleId: str
    distance: float
    load: float
    stops: list[RouteStop]


class UnassignedCustomer(BaseModel):
    customerId: str
    reason: Literal["capacity", "time_window", "no_vehicle"]


class RouteOptimizationResponse(BaseModel):
    """
    totalDistance and totalTravelTime cover the driving that the plan still
    asks for, the way back to the depot included; totalTravelTime leaves out
    waiting and service. objective is what the plan was optimized for.
    """

    totalDistance: float
    totalTravelTime: float
    objective: float
    trafficApplied: bool
    vehiclesUsed: int
    routes: list[VehicleRoute]


class RouteReplanResponse(RouteOptimizationResponse):
    unassigned: list[UnassignedCustomer]


def optimize_routes(request_manager, body: RouteOptimizationRequest, latest_forecasts=None) -> RouteOptimizationResponse:
    """latest_forecasts: callable that returns the latest traffic forecast per junction, for useTraffic."""
    plan = request_manager.handle(Request(
        task="vrp",
        timestamp=datetime.now(timezone.utc),
        data={
            "depot": _depot(body),
            "customers": [_customer(c) for c in body.customers],
            "options": {
                "vehicle_capacity": body.vehicleCapacity,
                "seed": body.seed,
                "max_vehicles": body.maxVehicles,
            },
            **_metric_and_traffic(request_manager, body, latest_forecasts),
        },
    ))

    vehicle_ids = [f"vehicle-{number}" for number in range(1, len(plan["routes"]) + 1)]

    return RouteOptimizationResponse(**_describe(plan, vehicle_ids))


def replan_routes(request_manager, body: RouteReplanRequest, latest_forecasts=None) -> RouteReplanResponse:
    vehicles = [
        [
            RouteStart(
                ("vehicle", vehicle.vehicleId), vehicle.position.x, vehicle.position.y,
                start_time=vehicle.availableAt, start_load=vehicle.load, on_the_road=True, name=vehicle.vehicleId,
            ),
            *(_customer(stop) for stop in vehicle.remainingStops),
        ]
        for vehicle in body.vehicles
    ]

    plan = request_manager.handle(Request(
        task="vrp",
        timestamp=datetime.now(timezone.utc),
        data={
            "mode": "replan",
            "depot": _depot(body),
            "vehicles": vehicles,
            "new_customers": [_customer(c) for c in body.newCustomers],
            "now": body.now,
            "allow_new_vehicles": body.allowNewVehicles,
            "options": {"vehicle_capacity": body.vehicleCapacity},
            **_metric_and_traffic(request_manager, body, latest_forecasts),
        },
    ))

    known = [vehicle.vehicleId for vehicle in body.vehicles]
    vehicle_ids = known + _new_vehicle_ids(len(plan["routes"]) - len(known), taken=set(known))

    return RouteReplanResponse(
        **_describe(plan, vehicle_ids),
        unassigned=[
            UnassignedCustomer(customerId=customer.id, reason=reason)
            for customer, reason in plan["unassigned"]
        ],
    )


def _depot(body):
    return Customer(DEPOT_ID, body.depot.x, body.depot.y, 0, 0, float("inf"), 0)


def _customer(c: RouteCustomer):
    return Customer(
        c.id, c.x, c.y, c.demand, c.readyTime,
        c.dueTime if c.dueTime is not None else float("inf"),
        c.serviceTime, c.priority,
    )


def _metric_and_traffic(request_manager, body, latest_forecasts):
    data = {"distance_fn": DISTANCES[body.metric]}

    if body.useTraffic:
        # Read once: the Kafka thread replaces forecasts while the plan is being computed.
        data["traffic"] = {
            "forecasts": latest_forecasts() if latest_forecasts else {},
            "junction_locations": (
                request_manager.traffic_anomaly_service.config.get("raw", {}).get("junction_locations", {})
            ),
        }

    return data


def _new_vehicle_ids(count, taken):
    """new-1, new-2, ... skipping ids that vehicles of the request already carry."""
    ids = []
    number = 0

    while len(ids) < count:
        number += 1

        if f"new-{number}" not in taken:
            ids.append(f"new-{number}")

    return ids


def _describe(plan, vehicle_ids):
    """Response fields of a plan, measured with the distance and travel-time functions it was made with."""
    distance_fn, time_fn = plan["distance_fn"], plan["time_fn"]

    routes = [
        VehicleRoute(
            vehicle=number,
            vehicleId=vehicle_id,
            distance=route_distance([route], distance_fn),
            load=route_load(route),
            stops=[
                RouteStop(
                    customerId=customer.id,
                    arrivalTime=arrival,
                    departureTime=departure,
                    priority=customer.priority,
                    late=arrival > customer.due,
                )
                for customer, arrival, departure in route_schedule(route, time_fn)
            ],
        )
        for number, (vehicle_id, route) in enumerate(zip(vehicle_ids, plan["routes"]), start=1)
    ]

    return {
        "totalDistance": route_distance(plan["routes"], distance_fn),
        "totalTravelTime": route_distance(plan["routes"], time_fn),
        "objective": plan["cost"],
        "trafficApplied": plan["traffic_applied"],
        "vehiclesUsed": sum(1 for route in routes if route.stops),
        "routes": routes,
    }
