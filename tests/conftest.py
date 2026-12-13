import pytest


@pytest.fixture
def uplink_json() -> dict:
    """An uplink event as ChirpStack v4's MQTT integration publishes it (JSON).

    Includes fields we don't model (adr, dr, confirmed, rxInfo, txInfo) to
    prove they are ignored.
    """
    return {
        "deduplicationId": "5f3c2a1e-8b7d-4c6a-9e1f-2d3b4c5a6e7f",
        "time": "2026-12-13T10:00:01Z",
        "deviceInfo": {
            "tenantId": "52f14cd4-c6f1-4fbd-8f87-4025e1d49242",
            "tenantName": "mqtt-lab",
            "applicationId": "b4e0f3a2-6c1d-4f2e-9a7b-3d5c8e1f0a42",
            "applicationName": "water-quality",
            "deviceProfileId": "0b6e2b6c-3f1e-4a8e-9c6d-1e2f3a4b5c6d",
            "deviceProfileName": "sim-probe",
            "deviceName": "river-probe-1",
            "devEui": "0004a30b001a2b3c",
            "tags": {"site": "limmat-zurich"},
        },
        "devAddr": "001a2b3c",
        "adr": True,
        "dr": 5,
        "fCnt": 1234,
        "fPort": 1,
        "confirmed": False,
        "data": "eyJ4IjogMX0=",
        "object": {
            "measured_at": "2026-12-13T10:00:00Z",
            "values": {"temperature": 12.31, "conductivity": 352.0},
        },
        "rxInfo": [{"gatewayId": "0016c001ff10a235", "rssi": -57, "snr": 10.0}],
        "txInfo": {"frequency": 868100000},
    }
