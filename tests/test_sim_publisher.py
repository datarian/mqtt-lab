import json
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from mqtt_lab.mapping import Reading, to_readings
from mqtt_lab.models import UplinkEvent
from mqtt_lab.sim.config import (
    ApplicationConfig,
    BrokerConfig,
    DeviceConfig,
    SignalConfig,
)
from mqtt_lab.sim.publisher import Publisher, build_uplink, uplink_topic

APP = ApplicationConfig(
    id=UUID("b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42"), name="water-quality"
)
DEVICE = DeviceConfig(
    dev_eui="0004a30b001a2b3c",
    name="river-probe-1",
    site="limmat-zurich",
    interval=timedelta(seconds=60),
    signals={"temperature": SignalConfig(base=12.0)},
)
MEASURED = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
RECEIVED = datetime(2026, 12, 13, 10, 0, 1, tzinfo=UTC)


def _uplink() -> UplinkEvent:
    return build_uplink(APP, DEVICE, 7, MEASURED, RECEIVED, {"temperature": 12.3})


def test_topic_is_chirpstack_default():
    assert (
        uplink_topic(APP.id, DEVICE.dev_eui)
        == "application/b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42/device/0004a30b001a2b3c/event/up"
    )


def test_uplink_fields():
    event = _uplink()
    assert event.time == RECEIVED
    assert event.f_cnt == 7
    assert event.f_port == 1
    assert event.dev_addr == "001a2b3c"
    assert event.device_info.dev_eui == "0004a30b001a2b3c"
    assert event.device_info.device_name == "river-probe-1"
    assert event.device_info.application_id == str(APP.id)
    assert event.device_info.tags == {"site": "limmat-zurich"}
    assert event.object is not None
    assert event.object.measured_at == MEASURED
    assert json.loads(event.data) == json.loads(event.object.model_dump_json())


def test_each_uplink_gets_a_new_deduplication_id():
    assert _uplink().deduplication_id != _uplink().deduplication_id


def test_wire_json_round_trips_through_the_contract():
    event = _uplink()
    wire = event.model_dump_json(by_alias=True)
    assert "deduplicationId" in json.loads(wire)
    assert UplinkEvent.model_validate_json(wire) == event


def test_simulated_uplink_maps_to_readings():
    assert to_readings(_uplink()) == [
        Reading(site="limmat-zurich", signal="temperature", time=MEASURED, value=12.3)
    ]


class _FakeClient:
    def __init__(self) -> None:
        self.payloads: list[tuple[str, str, int]] = []

    def publish(self, topic, payload, qos):
        self.payloads.append((topic, payload, qos))
        return SimpleNamespace(mid=len(self.payloads))


def _publisher() -> tuple[Publisher, _FakeClient]:
    publisher = Publisher(BrokerConfig(), client_id="test")
    fake = _FakeClient()
    publisher._client = fake  # type: ignore[assignment]
    return publisher, fake


def test_publish_sends_identical_copies_and_counts_them():
    publisher, fake = _publisher()

    info = publisher.publish("t", _uplink(), copies=2)

    assert len(fake.payloads) == 3
    assert len(set(fake.payloads)) == 1  # byte-identical, QoS 1
    assert fake.payloads[0][2] == 1
    assert (publisher.published, publisher.duplicates) == (3, 2)
    assert info.mid == 3
    assert "incl. 2 duplicates" in publisher.summary()


def test_connect_to_unreachable_broker_raises_connection_error():
    publisher = Publisher(BrokerConfig(host="127.0.0.1", port=1), client_id="test")
    with pytest.raises(ConnectionError, match="127.0.0.1:1"):
        publisher.connect()


def test_publish_stats_sends_the_counters_with_qos_0():
    publisher, fake = _publisher()
    publisher.publish("t", _uplink(), copies=1)

    publisher.publish_stats("sim")

    topic, payload, qos = fake.payloads[-1]
    assert (topic, qos) == ("lab/stats/sim", 0)
    assert json.loads(payload) == {"published": 2, "duplicates": 1, "acked": 0}


def test_acked_counts_pubacks_of_uplinks_only():
    publisher, _ = _publisher()
    uplink = publisher.publish("t", _uplink())  # mid 1, QoS 1
    stats = publisher.publish_stats("sim")  # mid 2, QoS 0: on_publish fires when sent

    publisher._on_publish(None, None, stats.mid, None, None)
    publisher._on_publish(None, None, uplink.mid, None, None)
    publisher._on_publish(None, None, uplink.mid, None, None)  # repeated callback

    assert publisher.acked == 1
