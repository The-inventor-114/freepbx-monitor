import pytest
from pydantic import ValidationError

from backend.models import Telemetry
from collector.demo import ami_data
from tests.test_state import message


def test_synthetic_inventory_is_valid_and_has_no_live_identifiers():
    packet = message(data=ami_data())
    assert len(packet.data.extensions) == 8
    assert all(trunk.id.startswith("trunk-") for trunk in packet.data.trunks)


@pytest.mark.parametrize("changes", [
    {"data": {"cpu_percent": 101, "memory_percent": 20, "disk_percent": 10}, "source": "os"},
    {"data": {"cpu_percent": float("nan"), "memory_percent": 20, "disk_percent": 10},
     "source": "os"},
    {"kind": "heartbeat"},
    {"source": "os"},
    {"sequence": True},
    {"sequence": 0},
])
def test_invalid_telemetry_is_rejected(changes):
    values = message(data=ami_data()).model_dump(mode="json")
    values.update(changes)
    with pytest.raises(ValidationError):
        Telemetry.model_validate(values)


def test_duplicate_extension_ids_rejected():
    data = ami_data()
    data["extensions"].append(data["extensions"][0])
    with pytest.raises(ValidationError):
        message(data=data)
