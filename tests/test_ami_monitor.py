import socket
import threading

from collector.ami import SNAPSHOTS, AMIClient
from collector.monitor import ACTIONS, capture, observe
from collector.snapshot import SnapshotError
from tests.test_ami import frame
from tests.test_ami_snapshot import inventory, rows


def test_full_snapshot_over_real_socket_with_secrets_discarded():
    local, remote = socket.socketpair()
    seen = []
    failures = []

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
                    action = headers["Action"]
                    assert action == expected
                    seen.append(action)
                    identifier = headers["ActionID"]
                    complete, events = SNAPSHOTS[action]
                    wire = frame(Response="Success", ActionID=identifier)
                    if action == "PJSIPShowRegistrationsOutbound":
                        wire += frame(Event="AuthDetail", ActionID=identifier, Password="redact-me")
                    for row in rows()[action]:
                        wire += frame(**{**row, "Event": row.get("Event", events[0]),
                                         "ActionID": identifier, "Secret": "redact-me"})
                    remote.sendall(wire + frame(Event=complete, ActionID=identifier))
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=server)
    thread.start()
    ami = AMIClient(local)
    try:
        observation = capture(ami, inventory())
        assert observation.status == "fresh"
        assert observation.snapshot.data.extensions[0].availability == "available"
        assert "redact-me" not in observation.snapshot.data.model_dump_json()
    finally:
        ami.close()
        thread.join(timeout=6)
    assert not thread.is_alive()
    assert failures == []
    assert seen == list(ACTIONS)


class FakeClient:
    def __init__(self, dirty=False, fail=False):
        self.drains = 0
        self.dirty = dirty
        self.fail = fail
        self.closed = False
        self.event_counter = 0
        self.row_versions = {}
        self.request_starts = {}
        self.request_ends = {}
        self.requests = []

    def drain_events(self):
        self.drains += 1
        return [{"Event": "ExtensionStatus"}] if self.dirty and self.drains == 2 else []

    def request(self, action, **kwargs):
        self.requests.append(action)
        if self.fail:
            raise ConnectionError("synthetic private payload")
        if action == "Ping":
            return []
        values = rows()[action]
        self.request_starts[action] = self.event_counter
        self.row_versions[action] = [self.event_counter] * len(values)
        self.request_ends[action] = self.event_counter
        return values

    def _ordered(self, events):
        result = []
        for event in events:
            self.event_counter += 1
            result.append((self.event_counter, event))
        return result

    def drain_ordered_events(self):
        return self._ordered(self.drain_events())

    def listen_ordered(self, seconds):
        return self._ordered(self.listen(seconds))

    def close(self):
        self.closed = True


def test_interleaved_events_do_not_produce_false_fresh_snapshot():
    result = capture(FakeClient(dirty=True), inventory())
    assert result.status == "incomplete"
    assert result.snapshot is None


def test_disconnect_clears_state_then_reconnects_with_a_full_snapshot():
    broken = FakeClient(fail=True)
    recovered = FakeClient()
    clients = iter([broken, recovered])
    stop = threading.Event()
    observations = observe(lambda: next(clients), inventory, stop=stop, retry_seconds=0)
    assert next(observations).status == "offline"
    assert next(observations).status == "fresh"
    assert broken.closed
    stop.set()
    observations.close()
    assert recovered.closed


class NoWait:
    def is_set(self):
        return False

    def wait(self, seconds):
        return False


def test_malformed_live_event_invalidates_before_a_new_full_snapshot():
    client = FakeClient()
    client.listen = lambda seconds: [{"Event": "ExtensionStatus"}]
    observations = observe(lambda: client, inventory, stop=NoWait())
    assert next(observations).status == "fresh"
    update = next(observations)
    assert update.status == "incomplete"
    assert update.snapshot is None
    assert next(observations).status == "fresh"
    observations.close()
    assert client.closed


def test_failed_inventory_refresh_invalidates_previous_fresh_result():
    client = FakeClient()
    client.listen = lambda seconds: [{"Event": "Reload"}]
    calls = 0

    def loader():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise SnapshotError("inventory_invalid")
        return inventory()

    observations = observe(lambda: client, loader, stop=NoWait())
    assert next(observations).status == "fresh"
    assert next(observations).status == "incomplete"
    failure = next(observations)
    assert failure.status == "incomplete"
    assert failure.reason == "inventory_unavailable"
    observations.close()
    assert client.closed


def test_ami_failure_does_not_erase_inventory_observation_time():
    class Source:
        observed_at = 1000

        def __call__(self):
            return inventory()

    client = FakeClient()

    def disconnect(seconds):
        raise ConnectionError("synthetic disconnect")

    client.listen = disconnect
    observations = observe(lambda: client, Source(), stop=NoWait())
    assert next(observations).inventory_observed_at == 1000
    offline = next(observations)
    assert offline.status == "offline"
    assert offline.inventory_observed_at == 1000
    observations.close()
