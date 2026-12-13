import json
from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from mqtt_lab.models import DecodedPayload, UplinkEvent


def test_parses_chirpstack_json_and_ignores_unmodelled_fields(uplink_json):
    event = UplinkEvent.model_validate_json(json.dumps(uplink_json))

    assert event.deduplication_id == UUID("5f3c2a1e-8b7d-4c6a-9e1f-2d3b4c5a6e7f")
    assert event.time == datetime(2026, 12, 13, 10, 0, 1, tzinfo=UTC)
    assert event.device_info.dev_eui == "0004a30b001a2b3c"
    assert event.device_info.tags == {"site": "limmat-zurich"}
    assert event.f_cnt == 1234
    assert event.data == b'{"x": 1}'
    assert event.object == DecodedPayload(
        measured_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
        values={"temperature": 12.31, "conductivity": 352.0},
    )


def test_object_is_optional(uplink_json):
    del uplink_json["object"]
    assert UplinkEvent.model_validate_json(json.dumps(uplink_json)).object is None


def test_dumps_camel_case_and_base64_data(uplink_json):
    event = UplinkEvent.model_validate_json(json.dumps(uplink_json))
    dumped = json.loads(event.model_dump_json(by_alias=True))

    assert dumped["deduplicationId"] == uplink_json["deduplicationId"]
    assert dumped["deviceInfo"]["devEui"] == "0004a30b001a2b3c"
    assert dumped["fCnt"] == 1234
    assert dumped["data"] == "eyJ4IjogMX0="
    assert dumped["object"]["measured_at"] == "2026-12-13T10:00:00Z"


def test_round_trip_is_lossless(uplink_json):
    event = UplinkEvent.model_validate_json(json.dumps(uplink_json))
    again = UplinkEvent.model_validate_json(event.model_dump_json(by_alias=True))
    assert again == event


def test_raw_bytes_can_be_passed_in_python(uplink_json):
    event = UplinkEvent.model_validate_json(json.dumps(uplink_json))
    rebuilt = event.model_copy(update={"data": b"raw"})
    assert json.loads(rebuilt.model_dump_json(by_alias=True))["data"] == "cmF3"


def test_naive_timestamps_are_rejected(uplink_json):
    uplink_json["object"]["measured_at"] = "2026-12-13T10:00:00"
    with pytest.raises(ValidationError):
        UplinkEvent.model_validate_json(json.dumps(uplink_json))
