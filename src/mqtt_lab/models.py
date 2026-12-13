"""ChirpStack v4 uplink event, as published by its MQTT integration (JSON).

Field semantics follow ChirpStack's integration.proto (UplinkEvent, DeviceInfo).
Only fields we use are modelled; unknown fields are ignored (pydantic default),
so real ChirpStack payloads parse unchanged.
"""

from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt, RootModel
from pydantic.alias_generators import to_camel


class _ChirpStackModel(BaseModel):
    """camelCase on the wire, snake_case in Python."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )


class DeviceInfo(_ChirpStackModel):
    tenant_id: str
    tenant_name: str
    application_id: str
    application_name: str
    device_profile_id: str
    device_profile_name: str
    device_name: str
    dev_eui: str
    tags: dict[str, str] = {}


class DecodedPayload(BaseModel):
    """Content of `object`: the output of our (simulated) device codec."""

    measured_at: AwareDatetime
    values: dict[str, float]  # signal name -> value


class UplinkEvent(_ChirpStackModel):
    deduplication_id: UUID
    time: AwareDatetime  # when ChirpStack received the uplink
    device_info: DeviceInfo
    dev_addr: str
    f_cnt: int
    f_port: int
    data: bytes  # raw FRMPayload; base64 in JSON
    object: DecodedPayload | None = None  # only set when a codec is configured


STATS_PREFIX = "lab/stats/"  # + source, e.g. lab/stats/sim


class ClientStats(RootModel[dict[str, NonNegativeInt]]):
    """Client counters on `lab/stats/<source>`: name -> cumulative count since start.

    Published by the simulator and the ingest, stored by the metrics bridge.
    """
