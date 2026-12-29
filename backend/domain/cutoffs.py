from datetime import datetime, timedelta


def legs(status: str, need_pickup: bool, need_drop: bool) -> tuple[bool, bool]:
    """A cab leg is needed only when the person comes to the office."""
    office = status == "OFFICE"
    return office and need_pickup, office and need_drop


def refusal(
    start: datetime,
    end: datetime,
    at: datetime,
    current: tuple[bool, bool],
    wanted: tuple[bool, bool],
    cutoffs: dict,
) -> str | None:
    if current[0] != wanted[0] and at > start - timedelta(hours=cutoffs["pickup_hours"]):
        return "Pickup cut-off has passed. Contact the transport desk."
    if current[1] != wanted[1] and at > end - timedelta(hours=cutoffs["drop_hours"]):
        return "Drop cut-off has passed. Contact the transport desk."
    return None