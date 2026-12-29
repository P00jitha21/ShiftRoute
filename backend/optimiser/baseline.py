"""Imitates a manual transport desk: fill cabs area by area, then patch safety."""
from datetime import timedelta

from backend.domain.kpi import TripPlan
from backend.domain.policy import DROP, PICKUP
from backend.geo.distance import drive_min, road_km
from backend.settings import settings


def _hire_escorts_as_needed() -> bool:
    """baseline.escort_policy: hire_as_needed lets the manual baseline hire an
    escort for every protected trip so it carries the same riders as the
    optimised plan instead of leaving them without a cab."""
    return settings().get("baseline", {}).get("escort_policy") == "hire_as_needed"


def _order(group, direction, office_point):
    def distance(rider):
        return road_km(office_point, (rider.lat, rider.lng))

    if direction == PICKUP:
        ordered = sorted(group, key=distance, reverse=True)
        if ordered[0].protected:
            man = next((r for r in ordered if not r.protected), None)
            if man:
                ordered.remove(man)
                ordered.insert(0, man)
        return ordered
    return sorted(group, key=lambda r: (not r.protected, distance(r)))


def manual_trips(riders, direction, wave_at, areas, office_point, cabs, max_ride_min,
                 escorts_available=None, unplaced=None, resource_state=None):
    """Build area-local manual routes within the supplied fleet and escort limits."""
    available = {name: max(0, values["count"]) for name, values in cabs.items()}
    hire_escorts = _hire_escorts_as_needed()
    escorts_left = (settings()["escorts"]["count"] if escorts_available is None
                    else max(0, escorts_available))
    if hire_escorts:
        # The manual baseline hires an escort for every protected trip, so
        # both plans carry the same riders.
        escorts_left = float("inf")
    unplaced = unplaced if unplaced is not None else []
    by_area = {}
    for r in sorted(riders, key=lambda r: (areas.get(r.token) or "", r.token)):
        by_area.setdefault(areas.get(r.token) or "", []).append(r)

    def build(group):
        ordered = _order(group, direction, office_point)
        exposed = ordered[0] if direction == PICKUP else ordered[-1]
        escorted = exposed.protected
        return TripPlan(direction, wave_at, ordered, "", escorted)

    trips = []
    for group in by_area.values():
        remaining = list(group)
        while remaining:
            viable = [name for name, count in available.items() if count > 0]
            if not viable:
                unplaced.extend(r.token for r in remaining)
                break
            largest = max(cabs[name]["seats"] for name in viable)
            selected = None
            failure = "NO_CAB"
            for size in range(min(largest, len(remaining)), 0, -1):
                trip = build(remaining[:size])
                fitting = [name for name in viable
                           if size + int(trip.escorted) <= cabs[name]["seats"]]
                if not fitting:
                    failure = "NO_CAB"
                    continue
                path = [(r.lat, r.lng) for r in trip.riders]
                path = path + [office_point] if direction == PICKUP else [office_point] + path
                ride = sum(drive_min(road_km(a, b), wave_at)
                           for a, b in zip(path, path[1:]))
                ride += settings()["travel"]["stop_min"] * (size - 1)
                if ride > max_ride_min:
                    failure = "RIDE_TOO_LONG"
                    continue
                dead_min = (drive_min(road_km(office_point, path[0]), wave_at)
                            if direction == PICKUP else 0)
                elapsed = ride + dead_min
                start = (wave_at - timedelta(minutes=elapsed)
                         if direction == PICKUP else wave_at)
                end = (wave_at if direction == PICKUP
                       else wave_at + timedelta(minutes=elapsed))
                return_min = (drive_min(road_km(path[-1], office_point), wave_at)
                              if direction == DROP else 0)
                if resource_state is not None:
                    cabs_free = {
                        name: [index for index, free in enumerate(resource_state["cabs"][name])
                               if free is None or free <= start]
                        for name in fitting
                    }
                    fitting = [name for name in fitting if cabs_free[name]]
                    if not fitting:
                        failure = "NO_CAB"
                        continue
                if trip.escorted:
                    if resource_state is None:
                        if escorts_left <= 0:
                            failure = "DISPATCH_BLOCKED_NO_ESCORT"
                            continue
                        escort_slot = None
                    else:
                        escort_slot = next((index for index, free in
                                            enumerate(resource_state["escorts"])
                                            if free is None or free <= start), None)
                        if escort_slot is None and hire_escorts:
                            # Hire one more escort instead of dropping the rider.
                            resource_state["escorts"].append(None)
                            escort_slot = len(resource_state["escorts"]) - 1
                        if escort_slot is None:
                            failure = "DISPATCH_BLOCKED_NO_ESCORT"
                            continue
                else:
                    escort_slot = None
                cab_type = min(fitting, key=lambda name: cabs[name]["seats"])
                trip.cab_type = cab_type
                cab_slot = (cabs_free[cab_type][0] if resource_state is not None else None)
                selected = (trip, size, cab_type, end, return_min, cab_slot, escort_slot)
                break
            if selected is None:
                unplaced.append(remaining[0].token)
                remaining = remaining[1:]
                if failure == "NO_CAB" and not any(
                        count > 0 for count in available.values()):
                    unplaced.extend(r.token for r in remaining)
                    break
                continue
            trip, size, cab_type, end, return_min, cab_slot, escort_slot = selected
            trips.append(trip)
            if resource_state is None:
                available[cab_type] -= 1
                escorts_left -= int(trip.escorted)
            else:
                gap = timedelta(minutes=settings()["travel"]["turnaround_min"] + return_min)
                resource_state["cabs"][cab_type][cab_slot] = end + gap
                if escort_slot is not None:
                    resource_state["escorts"][escort_slot] = end + gap
            remaining = remaining[size:]
    return trips