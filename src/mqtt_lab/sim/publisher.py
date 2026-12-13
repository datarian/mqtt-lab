"""Build ChirpStack-shaped uplink events and publish them over MQTT."""

import logging
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from mqtt_lab.models import (
    STATS_PREFIX,
    ClientStats,
    DecodedPayload,
    DeviceInfo,
    UplinkEvent,
)
from mqtt_lab.sim.config import ApplicationConfig, BrokerConfig, DeviceConfig

log = logging.getLogger(__name__)

# Fields ChirpStack requires but the demo doesn't vary: fixed, deterministic values.
_TENANT_ID = uuid5(NAMESPACE_URL, "mqtt-lab/tenant")
_TENANT_NAME = "mqtt-lab"
_DEVICE_PROFILE_ID = uuid5(NAMESPACE_URL, "mqtt-lab/device-profile/sim-probe")
_DEVICE_PROFILE_NAME = "sim-probe"
_F_PORT = 1


def uplink_topic(application_id: UUID, dev_eui: str) -> str:
    return f"application/{application_id}/device/{dev_eui}/event/up"


def build_uplink(
    application: ApplicationConfig,
    device: DeviceConfig,
    f_cnt: int,
    measured_at: datetime,
    received_at: datetime,
    values: dict[str, float],
) -> UplinkEvent:
    payload = DecodedPayload(measured_at=measured_at, values=values)
    return UplinkEvent(
        deduplication_id=uuid4(),
        time=received_at,
        device_info=DeviceInfo(
            tenant_id=str(_TENANT_ID),
            tenant_name=_TENANT_NAME,
            application_id=str(application.id),
            application_name=application.name,
            device_profile_id=str(_DEVICE_PROFILE_ID),
            device_profile_name=_DEVICE_PROFILE_NAME,
            device_name=device.name,
            dev_eui=device.dev_eui,
            tags={"site": device.site},
        ),
        dev_addr=device.dev_eui[-8:],
        f_cnt=f_cnt,
        f_port=_F_PORT,
        data=payload.model_dump_json().encode(),
        object=payload,
    )


class Publisher:
    """paho client publishing UplinkEvents with QoS 1, counting publishes and PUBACKs."""

    def __init__(self, broker: BrokerConfig, client_id: str) -> None:
        self.broker = broker
        self.published = 0
        self.duplicates = 0
        self.acked = 0
        self._unacked: set[int] = set()  # mids of uplinks still waiting for a PUBACK
        self._client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=client_id)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_publish = self._on_publish

    def connect(self) -> None:
        try:
            self._client.connect(self.broker.host, self.broker.port)
        except OSError as e:
            raise ConnectionError(
                f"cannot reach MQTT broker at {self.broker.host}:{self.broker.port}: {e}"
            ) from e
        self._client.loop_start()  # network thread; reconnects automatically

    def publish(
        self, topic: str, event: UplinkEvent, copies: int = 0
    ) -> mqtt.MQTTMessageInfo:
        """Publish the event, plus `copies` identical duplicates; returns the last info."""
        payload = event.model_dump_json(by_alias=True)
        info = self._client.publish(topic, payload, qos=1)
        self._unacked.add(info.mid)
        for _ in range(copies):
            info = self._client.publish(topic, payload, qos=1)
            self._unacked.add(info.mid)
        self.published += 1 + copies
        self.duplicates += copies
        return info

    def summary(self) -> str:
        return (
            f"published {self.published} (incl. {self.duplicates} duplicates), "
            f"acked {self.acked}"
        )

    def stats(self) -> ClientStats:
        return ClientStats(
            {
                "published": self.published,
                "duplicates": self.duplicates,
                "acked": self.acked,
            }
        )

    def publish_stats(self, source: str) -> mqtt.MQTTMessageInfo:
        """Counters on lab/stats/<source> for the metrics bridge; QoS 0, best-effort."""
        payload = self.stats().model_dump_json()
        return self._client.publish(f"{STATS_PREFIX}{source}", payload, qos=0)

    def close(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        log.info(
            "connected to %s:%s (%s)", self.broker.host, self.broker.port, reason_code
        )

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.warning("lost broker connection (%s); paho will reconnect", reason_code)
        else:
            log.info("disconnected from broker (%s)", reason_code)

    def _on_publish(self, client, userdata, mid, reason_code, properties) -> None:
        # Fires on PUBACK for QoS 1, but also when a QoS 0 message (stats) is sent:
        # count only uplinks. A PUBACK needs a broker round trip, so the mid is
        # always recorded before it arrives.
        if mid in self._unacked:
            self._unacked.discard(mid)
            self.acked += 1
