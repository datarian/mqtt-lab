import json
from datetime import UTC, datetime

import pytest

from mqtt_lab.mapping import MappingError, Reading, to_readings
from mqtt_lab.models import UplinkEvent


def _event(uplink_json) -> UplinkEvent:
    return UplinkEvent.model_validate_json(json.dumps(uplink_json))


def test_one_reading_per_signal_at_measured_at(uplink_json):
    measured_at = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)

    assert to_readings(_event(uplink_json)) == [
        Reading(
            site="limmat-zurich", signal="temperature", time=measured_at, value=12.31
        ),
        Reading(
            site="limmat-zurich", signal="conductivity", time=measured_at, value=352.0
        ),
    ]


def test_uses_measured_at_not_receive_time(uplink_json):
    uplink_json["time"] = "2026-12-13T12:00:00Z"  # delivered two hours late
    readings = to_readings(_event(uplink_json))
    assert {r.time for r in readings} == {datetime(2026, 12, 13, 10, 0, tzinfo=UTC)}


def test_missing_site_tag_raises(uplink_json):
    uplink_json["deviceInfo"]["tags"] = {}
    with pytest.raises(MappingError, match="0004a30b001a2b3c"):
        to_readings(_event(uplink_json))


def test_missing_object_raises(uplink_json):
    del uplink_json["object"]
    with pytest.raises(MappingError, match="no decoded object"):
        to_readings(_event(uplink_json))
