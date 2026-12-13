"""Map ChirpStack uplink events to rows of the `reading` table."""

from pydantic import AwareDatetime, BaseModel

from mqtt_lab.models import UplinkEvent


class Reading(BaseModel):
    site: str
    signal: str
    time: AwareDatetime
    value: float


class MappingError(ValueError):
    """The uplink cannot be turned into readings."""


def to_readings(event: UplinkEvent) -> list[Reading]:
    """One reading per signal; site from the device's `site` tag, time from `measured_at`."""
    if event.object is None:
        raise MappingError(f"uplink {event.deduplication_id} has no decoded object")
    site = event.device_info.tags.get("site")
    if site is None:
        raise MappingError(f"device {event.device_info.dev_eui} has no 'site' tag")
    return [
        Reading(site=site, signal=signal, time=event.object.measured_at, value=value)
        for signal, value in event.object.values.items()
    ]
