import json
from pathlib import Path

DASHBOARDS = Path(__file__).parents[1] / "grafana/provisioning/dashboards/json"


def _datasource_uids(node):
    if isinstance(node, dict):
        if "datasource" in node:
            yield node["datasource"].get("uid")
        for value in node.values():
            yield from _datasource_uids(value)
    elif isinstance(node, list):
        for value in node:
            yield from _datasource_uids(value)


def test_dashboards_use_only_the_provisioned_datasource():
    files = sorted(DASHBOARDS.glob("*.json"))
    assert files
    for file in files:
        assert set(_datasource_uids(json.loads(file.read_text()))) == {"timescaledb"}, (
            file.name
        )
