from uuid import uuid4

import pytest

from backend.models import Telemetry
from backend.state import State, TelemetryConflict


def message(sequence=1, source="ami", kind="snapshot", **changes):
    data = {"extensions": [], "trunks": [], "queues": [], "channels": 0}
    if source == "os":
        data = {"cpu_percent": 12, "memory_percent": 30, "disk_percent": 20}
    return Telemetry.model_validate({
        "schema_version": "1", "pbx_id": "demo-pbx", "session_id": SESSION,
        "session_started_at": 1000, "sequence": sequence, "kind": kind,
        "source": source if kind == "snapshot" else None,
        "observed_at": 1000 if kind == "snapshot" else None,
        "complete": True if kind == "snapshot" else None,
        "data": data if kind == "snapshot" else None, **changes,
    })


SESSION = str(uuid4())


def test_heartbeat_does_not_refresh_sources():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    state.apply(message(2, "os"), now=1000, monotonic=0)
    state.apply(message(3, kind="heartbeat"), now=1031, monotonic=31)
    view = state.overview(now=1031, monotonic=31)
    assert view["collector"]["status"] == "fresh"
    assert view["sources"]["ami"]["status"] == "stale"
    assert view["sources"]["os"]["status"] == "stale"


def test_os_refresh_does_not_hide_ami_failure():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    state.apply(message(2, "os", observed_at=1031), now=1031, monotonic=31)
    sources = state.overview(now=1031, monotonic=31)["sources"]
    assert sources["os"]["status"] == "fresh"
    assert sources["ami"]["status"] == "stale"


def test_duplicate_and_reordered_messages_are_rejected():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    with pytest.raises(TelemetryConflict):
        state.apply(message(), now=1001, monotonic=1)


def test_sequence_gap_requires_full_snapshot_for_each_source():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    state.apply(message(2, "os"), now=1000, monotonic=0)
    state.apply(message(4, kind="heartbeat"), now=1001, monotonic=1)
    assert state.overview(now=1001, monotonic=1)["sources"]["ami"]["status"] == "incomplete"
    state.apply(message(5), now=1002, monotonic=2)
    view = state.overview(now=1002, monotonic=2)
    assert view["sources"]["ami"]["status"] == "fresh"
    assert view["sources"]["os"]["status"] == "incomplete"


def test_partial_snapshot_preserves_objects_and_does_not_refresh_age():
    state = State()
    data = {"extensions": [{"id": "101", "name": "Demo", "availability": "available",
                            "occupancy": "idle"}], "trunks": [], "queues": [], "channels": 0}
    state.apply(message(data=data), now=1000, monotonic=0)
    state.apply(message(2, complete=False, observed_at=1005), now=1005, monotonic=5)
    source = state.overview(now=1005, monotonic=5)["sources"]["ami"]
    assert source["status"] == "incomplete"
    assert len(source["data"]["extensions"]) == 1
    assert source["age_seconds"] == 5


def test_new_session_resets_sources_and_rejects_old_session():
    state = State()
    state.apply(message(), now=1000, monotonic=0)
    state.apply(message(session_id=str(uuid4()), session_started_at=1001, observed_at=1001),
                now=1001, monotonic=1)
    assert state.overview(now=1001, monotonic=1)["sources"]["os"]["status"] == "missing"
    with pytest.raises(TelemetryConflict):
        state.apply(message(2), now=1002, monotonic=2)


def test_delayed_sample_is_immediately_stale():
    state = State()
    state.apply(message(), now=1040, monotonic=0)
    assert state.overview(now=1040, monotonic=0)["sources"]["ami"]["status"] == "stale"


def test_future_sample_and_backwards_source_time_are_rejected_atomically():
    state = State()
    with pytest.raises(TelemetryConflict):
        state.apply(message(observed_at=1100), now=1000, monotonic=0)
    state.apply(message(), now=1000, monotonic=0)
    with pytest.raises(TelemetryConflict):
        state.apply(message(2, observed_at=999), now=1001, monotonic=1)
    assert state.sequence == 1


def test_first_message_must_be_complete_snapshot_sequence_one():
    for candidate in [message(2), message(complete=False), message(kind="heartbeat")]:
        with pytest.raises(TelemetryConflict):
            State().apply(candidate, now=1000, monotonic=0)
