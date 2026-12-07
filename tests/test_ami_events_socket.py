import socket
import threading

import pytest

from collector.ami import SNAPSHOTS, AMIClient
from collector.monitor import ACTIONS, observe
from tests.test_ami import frame
from tests.test_ami_snapshot import inventory, rows


@pytest.mark.parametrize("contact_status, expected_availability", [
    ("Removed", "unavailable"), ("NonQualified", "unknown"),
])
@pytest.mark.parametrize("static_contact", [False, True])
def test_snapshot_interleaving_and_live_updates_over_real_socket_without_extra_queries(
        contact_status, expected_availability, static_contact):
    local, remote = socket.socketpair()
    release_hangup = threading.Event()
    finished = threading.Event()
    failures = []
    seen = []

    def server():
        try:
            with remote, remote.makefile("rb") as stream:
                remote.settimeout(5)
                remote.sendall(b"Asterisk Call Manager/11.0\r\n")
                for expected in ACTIONS:
                    headers = {}
                    while True:
                        line = stream.readline()
                        if line == b"\r\n":
                            break
                        key, value = line.decode().strip().split(": ", 1)
                        headers[key] = value
                    assert headers["Action"] == expected
                    seen.append(expected)
                    identifier = headers["ActionID"]
                    complete, events = SNAPSHOTS[expected]
                    wire = frame(Response="Success", ActionID=identifier)
                    if expected == "PJSIPShowContacts":
                        # Older than the subsequent hint row, so it must not win on replay.
                        wire += frame(Event="ExtensionStatus", Context="ext-local",
                                      Exten="101", Status="1")
                    values = rows()
                    values["IAXpeers"][0]["ObjectName"] = "peer-a/private-user"
                    if static_contact:
                        values["PJSIPShowEndpoints"][0]["Aor"] = "different-aor"
                        values["PJSIPShowContacts"] = [{
                            "Endpoint": "", "ObjectName": "different-aor@@" + "a" * 32,
                            "Uri": "sip:b@example.invalid", "Status": "Reachable"}]
                    for row in values[expected]:
                        wire += frame(**{**row, "Event": row.get("Event", events[0]),
                                         "ActionID": identifier})
                    if expected == "ExtensionStateList":
                        # Newer than the hint row, so it must be applied to the snapshot.
                        wire += frame(Event="ExtensionStatus", Context="ext-local",
                                      Exten="101", Status="0")
                    remote.sendall(wire + frame(Event=complete, ActionID=identifier))
                remote.sendall(
                    frame(Event="ExtensionStatus", Context="ext-local", Exten="101", Status="9")
                    + frame(Event="ContactStatus", EndpointName="phone-a",
                            URI="sip:b@example.invalid", ContactStatus=contact_status,
                            Secret="never-echo")
                    + frame(Event="Newchannel", Uniqueid="three")
                    + frame(Event="Newchannel", Uniqueid="three"))
                if release_hangup.wait(5):
                    remote.sendall(frame(Event="Hangup", Uniqueid="three")
                                   + frame(Event="Hangup", Uniqueid="three"))
                finished.wait(5)
        except BaseException as error:
            failures.append(error)

    worker = threading.Thread(target=server)
    worker.start()
    client = AMIClient(local)
    observations = observe(lambda: client, inventory, resync_seconds=60)
    try:
        initial = next(observations)
        assert initial.status == "fresh"
        assert initial.snapshot.data.extensions[0].occupancy == "idle"
        changed = next(observations)
        assert changed.status == "fresh"
        assert changed.snapshot.data.extensions[0].occupancy_flags == ["busy", "ringing"]
        assert changed.snapshot.data.extensions[0].availability == expected_availability
        assert changed.snapshot.data.channels == 3
        assert changed.observed_at == initial.observed_at
        assert "never-echo" not in changed.snapshot.data.model_dump_json()
        release_hangup.set()
        ended = next(observations)
        assert ended.status == "fresh"
        assert ended.snapshot.data.channels == 2
        assert ended.observed_at == initial.observed_at
        assert client.serial == len(ACTIONS)
    finally:
        observations.close()
        finished.set()
        worker.join(timeout=6)
    assert not worker.is_alive()
    assert failures == []
    assert seen == list(ACTIONS)
